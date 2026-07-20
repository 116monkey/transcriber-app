"""Recorder — orchestrator that wires TapManager + AggregateCapture +
MicStream + WAV writers into the two recording scenarios from
architecture-v4: online_meeting (dual-channel mic+system) and
in_person_meeting (mono mic only).

This module owns the strict start/stop ordering and the consumer thread
that drains both producer queues into the writer. It does NOT touch HAL
directly; tap/aggregate live behind TapManager, IOProc lives behind
AggregateCapture, mic lives behind MicStream.

Start order for online (load-bearing — see architecture.md
"Обязательный порядок старта потоков"):
    STEP1  TapManager.setup()             — tap + private aggregate, no IOProc
    STEP2  MicStream.start()              — PortAudio mic
    STEP3  AggregateCapture.start(agg_id) — direct CoreAudio IOProc

Stop order is strictly reversed:
    aggregate.stop() → mic.stop() → tap.teardown() → set stop_event →
    join consumer (final drain) → writer.close()

The consumer thread drains BOTH queues to empty per iteration, throttled
by one blocking mic.get(timeout≈0.05). HAL delivers ~93 blocks/s vs ~47
on mic; "one block per iteration" would saturate the aggregate queue
(maxsize=256) in ~5.5 s. Mic is drained BEFORE aggregate every iteration
because DualChannelWavWriter.add_right triggers a one-shot head-silence
fill sized by the L backlog at that instant — swapping the order
corrupts L/R alignment for the entire file.

Rollback on start() failure gates by "is this object on self?" rather
than local "did the step complete?" booleans. TapManager.setup() is
non-atomic (creates tap, then aggregate); if it raises between the two,
self._tap is not None and self._tap.teardown() must run to destroy the
partial state. Same principle keeps AggregateCapture/MicStream
idempotent on rollback after their start() failed.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from ..core.logging_setup import get_logger, log_event
from .base import RecorderState, RecorderStatus, RecordingMode, RecordingResult
from .coreaudio_ioproc import AggregateCapture
from .hal_trace import hal_trace
from .mic_stream import MicStream
from .tap_manager import TapManager
from .wav_writer import DualChannelWavWriter, MonoWavWriter

logger = get_logger("capture.recorder")

_CONSUMER_THROTTLE_TIMEOUT_S = 0.05
_CONSUMER_JOIN_TIMEOUT_S = 2.0


class Recorder:
    """Single-instance recorder orchestrator. Not reentrant."""

    SAMPLE_RATE = 48000

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._state: RecorderState = "idle"
        self._recording_id: str | None = None
        self._mode: RecordingMode | None = None
        self._file_path: Path | None = None
        self._started_at_iso: str | None = None
        self._started_at_monotonic: float | None = None
        self._final_duration: float | None = None
        self._final_sample_count: int | None = None
        self._error: str | None = None

        self._tap: TapManager | None = None
        self._aggregate: AggregateCapture | None = None
        self._mic: MicStream | None = None
        self._writer_dual: DualChannelWavWriter | None = None
        self._writer_mono: MonoWavWriter | None = None

        self._consumer_thread: threading.Thread | None = None
        self._consumer_stop_event: threading.Event = threading.Event()
        self._consumer_join_timed_out: bool = False

        self._last_stats: dict[str, Any] | None = None

    # ----- public API -------------------------------------------------

    def get_status(self) -> RecorderStatus:
        with self._lock:
            return RecorderStatus(
                state=self._state,
                recording_id=self._recording_id,
                mode=self._mode,
                started_at=self._started_at_iso,
                duration_seconds=self._current_duration_locked(),
                sample_count=self._current_sample_count_locked(),
                file_path=str(self._file_path) if self._file_path else None,
                error=self._error,
            )

    def last_stats(self) -> dict[str, Any] | None:
        """Snapshot of capture/writer counters from the most recent
        successful stop(). Reset to None at the start of each
        Recorder.start() call.

        ON THE ROLLBACK PATH (start() failure) THIS SNAPSHOT IS NOT
        TAKEN — last_stats() in the "failed" state returns None (if no
        prior success) or a stale snapshot from the previous successful
        recording. Do NOT rely on this for state in "failed"; the source
        of truth there is RecorderStatus.error. This is for smoke tests
        and diagnostics, not part of the REST API contract.

        Online schema:
            {"mic": <MicStream.stats()>,
             "aggregate": <AggregateCapture.stats()>,
             "writer": {"frames_written": int,
                        "add_after_close_count": int},
             "consumer_join_timeout": bool}
        In-person schema (NO "aggregate" key):
            {"mic": <MicStream.stats()>,
             "writer": {"samples_written": int,
                        "add_after_close_count": int},
             "consumer_join_timeout": bool}
        """
        with self._lock:
            return self._last_stats

    def reset_failed(self) -> bool:
        """Recover from the terminal "failed" state back to "idle".

        By the time _set_failed_locked ran, the failure rollback had
        already torn down every HAL object (tap, aggregate, mic stream,
        writer) — "failed" holds only diagnostic bookkeeping, so the
        reset is pure bookkeeping too. Without this, "failed" is a dead
        end: start() demands "idle" and stop() demands "recording", so
        one transient mic-open error (e.g. Bluetooth PortAudioError
        -9986) used to block all recording until a backend restart.

        Returns True if a reset happened, False if state wasn't
        "failed" (benign race — someone else already recovered it).
        """
        with self._lock:
            if self._state != "failed":
                return False
            previous_error = self._error
            self._reset_runtime_to_idle_locked()
            log_event(
                logger,
                "recording_failed_state_reset",
                {"previous_error": previous_error},
            )
            return True

    def start(self, output_path: Path, mode: RecordingMode) -> None:
        with self._lock:
            if self._state != "idle":
                log_event(
                    logger,
                    "recording_start_rejected",
                    {"current_state": self._state, "requested_mode": mode.value},
                    level=logging.WARNING,
                )
                raise RuntimeError(f"recorder_not_idle: state={self._state}")

            # Fresh per-recording state. _final_* / _last_stats from a
            # previous successful recording are cleared here, NOT in
            # _reset_runtime_to_idle_locked — that way get_status() and
            # last_stats() between stop() and the next start() still
            # report what just happened.
            self._last_stats = None
            self._error = None
            self._final_duration = None
            self._final_sample_count = None
            self._consumer_join_timed_out = False
            self._consumer_stop_event = threading.Event()
            self._recording_id = uuid.uuid4().hex
            self._mode = mode
            self._file_path = output_path
            self._state = "setting_up"

            log_event(
                logger,
                "recording_setup_started",
                {
                    "recording_id": self._recording_id,
                    "mode": mode.value,
                    "file_path": str(output_path),
                },
            )

            try:
                if mode == RecordingMode.ONLINE_MEETING:
                    self._start_online(output_path)
                elif mode == RecordingMode.IN_PERSON_MEETING:
                    self._start_in_person(output_path)
                else:
                    raise RuntimeError(f"unknown_recording_mode: {mode!r}")
            except BaseException as exc:
                error_repr = repr(exc)
                if mode == RecordingMode.ONLINE_MEETING:
                    self._rollback_online()
                else:
                    self._rollback_in_person()
                self._set_failed_locked(error_repr)
                raise

    def stop(self) -> RecordingResult:
        with self._lock:
            if self._state == "stopping":
                log_event(
                    logger,
                    "recording_stop_rejected",
                    {"current_state": self._state},
                    level=logging.WARNING,
                )
                raise RuntimeError("recorder_already_stopping")
            if self._state != "recording":
                log_event(
                    logger,
                    "recording_stop_rejected",
                    {"current_state": self._state},
                    level=logging.WARNING,
                )
                raise RuntimeError(f"recorder_not_recording: state={self._state}")

            mode = self._mode
            log_event(
                logger,
                "recording_stop_started",
                {
                    "recording_id": self._recording_id,
                    "mode": mode.value if mode else None,
                },
            )

            # Freeze wall-clock duration BEFORE switching to "stopping",
            # so a poller calling get_status() during the stop window
            # sees a stable, monotonically non-decreasing value instead
            # of 0.0 for a few hundred ms. _final_duration is later
            # overwritten with the precise writer-derived value once
            # writer.close() returns.
            if self._started_at_monotonic is not None:
                self._final_duration = time.monotonic() - self._started_at_monotonic
            else:
                self._final_duration = 0.0
            self._state = "stopping"

            if mode == RecordingMode.ONLINE_MEETING:
                return self._stop_online()
            elif mode == RecordingMode.IN_PERSON_MEETING:
                return self._stop_in_person()
            else:
                raise RuntimeError(f"unknown_recording_mode_on_stop: {mode!r}")

    # ----- online -----------------------------------------------------

    def _start_online(self, output_path: Path) -> None:
        # Writer first — opening writes the WAV header (~44 bytes).
        # Rollback unconditionally unlinks the file if any step below
        # raises (no samples are queued before the consumer starts, so
        # the file is header-only).
        self._writer_dual = DualChannelWavWriter(output_path)
        log_event(
            logger,
            "recording_writer_opened",
            {"path": str(output_path), "channels": 2},
        )

        # STEP1: tap + aggregate.
        hal_trace("recording_step_1_tap_setup_start", {})
        self._tap = TapManager()
        res = self._tap.setup()
        hal_trace(
            "recording_step_1_tap_setup_done",
            {
                "tap_id": res.tap_id,
                "aggregate_id": res.aggregate_id,
                "aggregate_uid": res.aggregate_uid,
                "tap_uuid": res.tap_uuid,
            },
        )

        # STEP2: mic BEFORE IOProc. Required by HAL ordering
        # (architecture.md "Обязательный порядок старта потоков"):
        # starting IOProc first poisons HAL so the next AudioDeviceStart
        # for mic hangs until a HID event arrives.
        hal_trace("recording_step_2_mic_start_start", {})
        self._mic = MicStream()
        self._mic.start()
        hal_trace(
            "recording_step_2_mic_started",
            {"device_name": self._mic.device_name()},
        )

        # STEP3: IOProc.
        hal_trace(
            "recording_step_3_ioproc_start_start",
            {"aggregate_id": res.aggregate_id},
        )
        self._aggregate = AggregateCapture()
        self._aggregate.start(res.aggregate_id)
        hal_trace(
            "recording_step_3_ioproc_started",
            {"aggregate_id": res.aggregate_id},
        )

        # Consumer starts AFTER all three producers are running, so
        # writer.add_left/right always reads from queues that are being
        # fed (no spurious head-silence sizing from consumer lag).
        self._consumer_thread = threading.Thread(
            target=self._consumer_online_loop,
            name="recorder-consumer-online",
            daemon=True,
        )
        self._consumer_thread.start()
        log_event(
            logger,
            "recording_consumer_started",
            {"mode": "online_meeting"},
        )

        self._started_at_monotonic = time.monotonic()
        self._started_at_iso = self._now_iso()
        self._state = "recording"
        log_event(
            logger,
            "recording_started",
            {
                "recording_id": self._recording_id,
                "mode": "online_meeting",
                "started_at": self._started_at_iso,
                "device_name": self._mic.device_name(),
            },
        )

    def _stop_online(self) -> RecordingResult:
        # Each producer.stop()/teardown() is best-effort: log and
        # continue so a single failure cannot block the rest of the
        # stop pipeline (otherwise a phantom aggregate or stuck consumer
        # could leak). Canonical hal_trace event is emitted right after
        # the call so acceptance-grep on tap_trace.log sees the step.
        try:
            if self._aggregate is not None:
                self._aggregate.stop()
        except BaseException as exc:
            log_event(
                logger,
                "recording_stop_step_1_ioproc_stop_error",
                {"error": repr(exc)},
                level=logging.ERROR,
            )
        hal_trace("recording_stop_step_1_ioproc_stopped", {})

        try:
            if self._mic is not None:
                self._mic.stop()
        except BaseException as exc:
            log_event(
                logger,
                "recording_stop_step_2_mic_stop_error",
                {"error": repr(exc)},
                level=logging.ERROR,
            )
        hal_trace("recording_stop_step_2_mic_stopped", {})

        try:
            if self._tap is not None:
                self._tap.teardown()
        except BaseException as exc:
            log_event(
                logger,
                "recording_stop_step_3_aggregate_destroy_error",
                {"error": repr(exc)},
                level=logging.ERROR,
            )
        hal_trace("recording_stop_step_3_aggregate_destroyed", {})

        # Drain remaining samples through the consumer, then stop it.
        # Producers are already silent at this point, so the consumer's
        # final-drain pass picks up everything left in the queues.
        self._consumer_stop_event.set()
        if self._consumer_thread is not None:
            self._consumer_thread.join(timeout=_CONSUMER_JOIN_TIMEOUT_S)
            if self._consumer_thread.is_alive():
                self._consumer_join_timed_out = True
                log_event(
                    logger,
                    "recording_consumer_join_timeout",
                    {
                        "timeout_s": _CONSUMER_JOIN_TIMEOUT_S,
                        "mode": "online_meeting",
                    },
                    level=logging.ERROR,
                )
            else:
                log_event(
                    logger,
                    "recording_consumer_joined",
                    {"mode": "online_meeting"},
                )

        # Close writer (best-effort — disk I/O can fail) and produce
        # the RecordingResult. The outer try/finally guarantees the
        # invariant "out of stopping is always idle": both start() and
        # stop() refuse a non-idle/non-recording state, so a stuck
        # "stopping" would brick the recorder until backend restart.
        # Writer has its own lock; safe even if a stuck consumer is
        # still calling add_left/right — those become silent no-ops
        # counted in add_after_close_count.
        try:
            assert self._writer_dual is not None
            writer_close_error: str | None = None
            try:
                frames, duration = self._writer_dual.close()
            except BaseException as exc:
                log_event(
                    logger,
                    "recording_stop_writer_close_error",
                    {"error": repr(exc)},
                    level=logging.ERROR,
                )
                frames = 0
                # _final_duration was frozen on entry to "stopping"
                # (wall-clock). Better than 0.0 for the caller.
                duration = self._final_duration or 0.0
                writer_close_error = repr(exc)
            self._final_duration = duration
            self._final_sample_count = frames

            mic_stats = self._mic.stats() if self._mic else {}
            agg_stats = self._aggregate.stats() if self._aggregate else {}
            writer_meta = {
                "frames_written": frames,
                "add_after_close_count": self._writer_dual.add_after_close_count(),
            }
            # Snapshot BEFORE clearing runtime refs.
            self._last_stats = {
                "mic": mic_stats,
                "aggregate": agg_stats,
                "writer": writer_meta,
                "consumer_join_timeout": self._consumer_join_timed_out,
                "writer_close_error": writer_close_error is not None,
            }

            log_event(
                logger,
                "recording_stop_writer_closed",
                {
                    "frames": frames,
                    "duration_seconds": duration,
                    "mic": mic_stats,
                    "aggregate": agg_stats,
                    "writer": writer_meta,
                    "writer_close_error": writer_close_error,
                },
            )

            recording_id = self._recording_id or ""
            file_path = self._file_path
            assert file_path is not None
            result = RecordingResult(
                recording_id=recording_id,
                file_path=file_path,
                mode=RecordingMode.ONLINE_MEETING,
                channels=2,
                sample_rate=self.SAMPLE_RATE,
                duration_seconds=duration,
            )

            log_event(
                logger,
                "recording_stopped",
                {
                    "recording_id": result.recording_id,
                    "mode": result.mode.value,
                    "duration_seconds": result.duration_seconds,
                    "channels": result.channels,
                },
            )

            return result
        finally:
            self._reset_runtime_to_idle_locked()

    def _consumer_online_loop(self) -> None:
        # Local refs are safe: queues and writer are thread-safe, the
        # loop is started AFTER all three are non-None and joined
        # BEFORE they are reset to None.
        assert self._mic is not None
        assert self._aggregate is not None
        assert self._writer_dual is not None
        mic_q: "queue.Queue[np.ndarray]" = self._mic.get_queue()
        agg_q: "queue.Queue[np.ndarray]" = self._aggregate.get_queue()
        w = self._writer_dual
        stop_event = self._consumer_stop_event

        try:
            while not stop_event.is_set():
                # Single blocking get on mic — throttles the loop so it
                # does not busy-spin between drains.
                try:
                    block = mic_q.get(timeout=_CONSUMER_THROTTLE_TIMEOUT_S)
                    w.add_left(block)
                except queue.Empty:
                    pass

                # ORDER IS LOAD-BEARING: drain mic queue BEFORE aggregate
                # queue. DualChannelWavWriter.add_right triggers a
                # ONE-SHOT head-silence fill sized by the L backlog at
                # that instant (wav_writer.py:75-82). Reading the L
                # backlog first means head-silence equals the real
                # STEP2→STEP3 gap plus consumer startup latency, not
                # random consumer scheduling jitter. Swapping the order
                # corrupts L/R timestamp alignment for the whole file.
                while True:
                    try:
                        w.add_left(mic_q.get_nowait())
                    except queue.Empty:
                        break
                while True:
                    try:
                        w.add_right(agg_q.get_nowait())
                    except queue.Empty:
                        break

            # Final drain after stop_event. Producers are already
            # stopped (aggregate.stop → mic.stop → tap.teardown happen
            # BEFORE stop_event.set() in _stop_online), so whatever is
            # in the queues now is the entire residual backlog.
            while True:
                try:
                    w.add_left(mic_q.get_nowait())
                except queue.Empty:
                    break
            while True:
                try:
                    w.add_right(agg_q.get_nowait())
                except queue.Empty:
                    break
        except BaseException as exc:
            # Consumer thread must not propagate — that would kill the
            # thread silently and leave the writer in an inconsistent
            # state. Surface via log instead.
            log_event(
                logger,
                "recording_consumer_exception",
                {"mode": "online_meeting", "error": repr(exc)},
                level=logging.ERROR,
            )

    def _rollback_online(self) -> None:
        # Reverse order of acquisition. Each step is best-effort and
        # WARNING-level: one failure must not block subsequent cleanup,
        # otherwise a phantom aggregate could survive. Gating is by
        # "object exists on self" (not by a per-step boolean) — this
        # is what makes the partial-setup case (tap created, aggregate
        # creation raised) clean up correctly.
        if self._aggregate is not None:
            try:
                self._aggregate.stop()
            except BaseException as exc:
                log_event(
                    logger,
                    "recording_rollback_step_aggregate_stop_failed",
                    {"error": repr(exc)},
                    level=logging.WARNING,
                )
        if self._mic is not None:
            try:
                self._mic.stop()
            except BaseException as exc:
                log_event(
                    logger,
                    "recording_rollback_step_mic_stop_failed",
                    {"error": repr(exc)},
                    level=logging.WARNING,
                )
        if self._tap is not None:
            try:
                # TapManager.teardown() is idempotent and handles
                # partial state (tap_manager.py:332-359). This is the
                # line that prevents phantom aggregates after a failed
                # setup() — see commit #2.6.
                self._tap.teardown()
            except BaseException as exc:
                log_event(
                    logger,
                    "recording_rollback_step_tap_teardown_failed",
                    {"error": repr(exc)},
                    level=logging.WARNING,
                )
        if self._writer_dual is not None:
            try:
                self._writer_dual.close()
            except BaseException as exc:
                log_event(
                    logger,
                    "recording_rollback_step_writer_close_failed",
                    {"error": repr(exc)},
                    level=logging.WARNING,
                )
        self._delete_empty_wav()

    # ----- in_person --------------------------------------------------

    def _start_in_person(self, output_path: Path) -> None:
        self._writer_mono = MonoWavWriter(output_path)
        log_event(
            logger,
            "recording_writer_opened",
            {"path": str(output_path), "channels": 1},
        )

        self._mic = MicStream()
        self._mic.start()
        log_event(
            logger,
            "recording_in_person_mic_started",
            {"device_name": self._mic.device_name()},
        )

        self._consumer_thread = threading.Thread(
            target=self._consumer_in_person_loop,
            name="recorder-consumer-in-person",
            daemon=True,
        )
        self._consumer_thread.start()
        log_event(
            logger,
            "recording_consumer_started",
            {"mode": "in_person_meeting"},
        )

        self._started_at_monotonic = time.monotonic()
        self._started_at_iso = self._now_iso()
        self._state = "recording"
        log_event(
            logger,
            "recording_started",
            {
                "recording_id": self._recording_id,
                "mode": "in_person_meeting",
                "started_at": self._started_at_iso,
                "device_name": self._mic.device_name(),
            },
        )

    def _stop_in_person(self) -> RecordingResult:
        try:
            if self._mic is not None:
                self._mic.stop()
        except BaseException as exc:
            log_event(
                logger,
                "recording_in_person_stop_step_1_mic_stop_error",
                {"error": repr(exc)},
                level=logging.ERROR,
            )
        log_event(
            logger,
            "recording_in_person_stop_step_1_mic_stopped",
            {},
        )

        self._consumer_stop_event.set()
        if self._consumer_thread is not None:
            self._consumer_thread.join(timeout=_CONSUMER_JOIN_TIMEOUT_S)
            if self._consumer_thread.is_alive():
                self._consumer_join_timed_out = True
                log_event(
                    logger,
                    "recording_consumer_join_timeout",
                    {
                        "timeout_s": _CONSUMER_JOIN_TIMEOUT_S,
                        "mode": "in_person_meeting",
                    },
                    level=logging.ERROR,
                )
            else:
                log_event(
                    logger,
                    "recording_in_person_stop_step_2_consumer_joined",
                    {},
                )

        # Same close-failure handling as _stop_online: best-effort
        # close + try/finally guarantees idle transition even on disk
        # I/O failure. Without this, a failed close() would leave the
        # recorder pinned in "stopping" forever (start/stop both refuse
        # that state).
        try:
            assert self._writer_mono is not None
            writer_close_error: str | None = None
            try:
                samples, duration = self._writer_mono.close()
            except BaseException as exc:
                log_event(
                    logger,
                    "recording_stop_writer_close_error",
                    {"error": repr(exc)},
                    level=logging.ERROR,
                )
                samples = 0
                duration = self._final_duration or 0.0
                writer_close_error = repr(exc)
            self._final_duration = duration
            self._final_sample_count = samples

            mic_stats = self._mic.stats() if self._mic else {}
            writer_meta = {
                "samples_written": samples,
                "add_after_close_count": self._writer_mono.add_after_close_count(),
            }
            # In-person schema: NO "aggregate" key — in-person never
            # creates a tap/aggregate.
            self._last_stats = {
                "mic": mic_stats,
                "writer": writer_meta,
                "consumer_join_timeout": self._consumer_join_timed_out,
                "writer_close_error": writer_close_error is not None,
            }

            log_event(
                logger,
                "recording_in_person_stop_step_3_writer_closed",
                {
                    "samples": samples,
                    "duration_seconds": duration,
                    "mic": mic_stats,
                    "writer": writer_meta,
                    "writer_close_error": writer_close_error,
                },
            )

            recording_id = self._recording_id or ""
            file_path = self._file_path
            assert file_path is not None
            result = RecordingResult(
                recording_id=recording_id,
                file_path=file_path,
                mode=RecordingMode.IN_PERSON_MEETING,
                channels=1,
                sample_rate=self.SAMPLE_RATE,
                duration_seconds=duration,
            )

            log_event(
                logger,
                "recording_stopped",
                {
                    "recording_id": result.recording_id,
                    "mode": result.mode.value,
                    "duration_seconds": result.duration_seconds,
                    "channels": result.channels,
                },
            )

            return result
        finally:
            self._reset_runtime_to_idle_locked()

    def _consumer_in_person_loop(self) -> None:
        assert self._mic is not None
        assert self._writer_mono is not None
        mic_q: "queue.Queue[np.ndarray]" = self._mic.get_queue()
        w = self._writer_mono
        stop_event = self._consumer_stop_event

        try:
            while not stop_event.is_set():
                try:
                    block = mic_q.get(timeout=_CONSUMER_THROTTLE_TIMEOUT_S)
                    w.add_samples(block)
                except queue.Empty:
                    pass
                while True:
                    try:
                        w.add_samples(mic_q.get_nowait())
                    except queue.Empty:
                        break

            while True:
                try:
                    w.add_samples(mic_q.get_nowait())
                except queue.Empty:
                    break
        except BaseException as exc:
            log_event(
                logger,
                "recording_consumer_exception",
                {"mode": "in_person_meeting", "error": repr(exc)},
                level=logging.ERROR,
            )

    def _rollback_in_person(self) -> None:
        if self._mic is not None:
            try:
                self._mic.stop()
            except BaseException as exc:
                log_event(
                    logger,
                    "recording_rollback_step_mic_stop_failed",
                    {"error": repr(exc)},
                    level=logging.WARNING,
                )
        if self._writer_mono is not None:
            try:
                self._writer_mono.close()
            except BaseException as exc:
                log_event(
                    logger,
                    "recording_rollback_step_writer_close_failed",
                    {"error": repr(exc)},
                    level=logging.WARNING,
                )
        self._delete_empty_wav()

    # ----- helpers ----------------------------------------------------

    def _delete_empty_wav(self) -> None:
        # On the rollback path the consumer never started, so no samples
        # were ever queued — the file is WAV header only. Unconditional
        # unlink is correct.
        if self._file_path is None:
            return
        try:
            self._file_path.unlink(missing_ok=True)
        except OSError as exc:
            log_event(
                logger,
                "recording_rollback_step_file_unlink_failed",
                {"path": str(self._file_path), "error": repr(exc)},
                level=logging.WARNING,
            )

    def _set_failed_locked(self, error_repr: str) -> None:
        self._state = "failed"
        self._error = error_repr
        # Runtime objects gone; mode/file_path/started_at_iso retained
        # for diagnostics.
        self._tap = None
        self._aggregate = None
        self._mic = None
        self._writer_dual = None
        self._writer_mono = None
        self._consumer_thread = None
        self._started_at_monotonic = None
        self._final_duration = 0.0
        self._final_sample_count = 0
        log_event(
            logger,
            "recording_failed",
            {
                "recording_id": self._recording_id,
                "mode": self._mode.value if self._mode else None,
                "error": error_repr,
            },
            level=logging.ERROR,
        )

    def _reset_runtime_to_idle_locked(self) -> None:
        # NOTE: _file_path, _final_duration, _final_sample_count, and
        # _last_stats are intentionally retained — they describe the
        # recording that just stopped, useful for get_status()/
        # last_stats() between stop() and the next start(). They are
        # cleared at the top of the next start().
        self._tap = None
        self._aggregate = None
        self._mic = None
        self._writer_dual = None
        self._writer_mono = None
        self._consumer_thread = None
        self._started_at_monotonic = None
        self._started_at_iso = None
        self._recording_id = None
        self._mode = None
        self._error = None
        self._state = "idle"

    def _now_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat(timespec="milliseconds")

    def _current_sample_count_locked(self) -> int:
        # No live counter — DualChannelWavWriter has no public
        # frames_written() getter and we agreed not to touch wav_writer
        # for this. Liveness during recording is observable via
        # duration_seconds.
        if self._state in ("idle", "failed"):
            return self._final_sample_count or 0
        return 0

    def _current_duration_locked(self) -> float:
        if self._state == "recording" and self._started_at_monotonic is not None:
            return time.monotonic() - self._started_at_monotonic
        if self._state == "stopping":
            return self._final_duration or 0.0
        if self._state in ("idle", "failed"):
            return self._final_duration or 0.0
        return 0.0
