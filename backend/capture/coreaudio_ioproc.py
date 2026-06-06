"""AggregateCapture — direct CoreAudio IOProc on an aggregate device.

Owns the IOProc lifecycle ONLY:
- AudioDeviceCreateIOProcID  → AudioDeviceStart (in start())
- AudioDeviceStop            → AudioDeviceDestroyIOProcID (in stop())

The aggregate and its sub-tap are owned by TapManager (commit #3).
This module receives aggregate_id as a parameter and never touches
AudioHardware* / Destroy* for tap or aggregate.

The Python IOProc callback runs on a CoreAudio HAL audio thread.
ctypes auto-acquires the GIL on entry, so writes to plain int
counters (callbacks_total, dropped_blocks, ...) are atomic w.r.t.
the reader (main thread). stats() observed during recording is an
eventually-consistent snapshot; stats() observed AFTER stop() is
final-consistent because HAL guarantees no more callbacks after
AudioDeviceStop returns.

queue.Queue.put_nowait takes a Python lock and allocates a deque
node — not academically RT-safe, but acceptable at 48k/512 frames
(~93 callbacks/s) into a maxsize=256 queue (~2.7s buffer, ~5x
margin). Overflow surfaces as dropped_blocks in stats().

Apple's documented quirk on Process Tap permission denial: setup
succeeds (noErr) and the IOProc fires with all-zero samples. This
module does NOT classify silence as a permission error — that
heuristic lives in the layer that knows expected signal levels (the
recorder or smoke). Here we just deliver whatever HAL gives us.

Mono-mixdown rule (single source of truth, mirrored in interleaved
and split branches):
    mono_f = (channel sum / channels)
    int16  = np.clip(mono_f * 32767.0, -32768, 32767).astype(np.int16)
Skipping the *32767 multiplier ON EITHER PATH silently produces a
near-zero int16 stream — an "all silence" symptom that was reviewed
out of an earlier draft.
"""
from __future__ import annotations

import ctypes
import logging
import queue
import threading
from typing import Any

import numpy as np

from ..core.logging_setup import get_logger, log_event
from .coreaudio_ctypes import (
    _CA,
    AudioBuffer,
    AudioBufferList,
    AudioDeviceIOProc,
    AudioDeviceIOProcID,
)
from .hal_trace import hal_trace

logger = get_logger("capture.coreaudio_ioproc")


class AggregateCaptureError(RuntimeError):
    """Raised by start()/stop() on HAL failure. Carries raw OSStatus."""

    def __init__(self, message: str, *, raw_status: int | None = None) -> None:
        super().__init__(message)
        self.raw_status = raw_status


class AggregateCapture:
    SAMPLE_RATE = 48000
    QUEUE_MAXSIZE = 256  # ~2.7 s buffer at ~93 callbacks/s; ~5x margin

    def __init__(self) -> None:
        self._aggregate_id: int = 0
        # Trampoline ref MUST stay on self while HAL holds the IOProcID.
        # Losing it lets ctypes GC the C entry point — audio-thread
        # segfault on the next callback.
        self._c_ioproc: AudioDeviceIOProc | None = None
        self._proc_id: AudioDeviceIOProcID | None = None

        self._queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=self.QUEUE_MAXSIZE)

        # All counters written ONLY from the audio thread, read from
        # the main thread. int += 1 is GIL-atomic. Reads during
        # recording are eventually-consistent; reads after
        # AudioDeviceStop are final-consistent (HAL guarantees no more
        # callbacks once Stop returns).
        self._callbacks_total: int = 0
        self._dropped_blocks: int = 0
        self._callback_exceptions: int = 0
        self._unexpected_layout_count: int = 0
        self._last_block_frames: int = 0

        # First-callback layout snapshot — written exactly once.
        self._first_callback_logged: bool = False
        self._last_layout: dict | None = None

        # Guards reentrant start()/stop() from the main thread.
        self._lifecycle_lock = threading.Lock()

    # --- public API ----------------------------------------------------

    def start(self, aggregate_id: int) -> None:
        with self._lifecycle_lock:
            if self._proc_id is not None:
                raise AggregateCaptureError("aggregate_capture_already_started")

            self._aggregate_id = int(aggregate_id)

            # STEP 1: register the IOProc.
            # CFUNCTYPE instance must be held on self for the entire
            # lifetime of the IOProcID. Defensive None-check after
            # assignment (assert evaporates under python -O; this is
            # the audio-thread RT-critical path — explicit raise).
            self._c_ioproc = AudioDeviceIOProc(self._py_ioproc)
            if self._c_ioproc is None:
                raise AggregateCaptureError(
                    "trampoline_assignment_failed: CFUNCTYPE returned None"
                )
            self._proc_id = AudioDeviceIOProcID()
            hal_trace("ioproc_create_attempt", {"aggregate_id": self._aggregate_id})
            status = _CA.AudioDeviceCreateIOProcID(
                self._aggregate_id,
                self._c_ioproc,
                None,
                ctypes.byref(self._proc_id),
            )
            status = int(status)
            if status != 0:
                hal_trace(
                    "ioproc_create_failed",
                    {"aggregate_id": self._aggregate_id, "raw_status": status},
                )
                log_event(
                    logger,
                    "ioproc_create_failed",
                    {"aggregate_id": self._aggregate_id, "raw_status": status},
                    level=logging.ERROR,
                )
                self._proc_id = None
                self._c_ioproc = None
                raise AggregateCaptureError(
                    f"AudioDeviceCreateIOProcID status={status}",
                    raw_status=status,
                )
            hal_trace(
                "ioproc_create_ok",
                {
                    "aggregate_id": self._aggregate_id,
                    "proc_id": int(self._proc_id.value or 0),
                },
            )

            # STEP 2: start the audio thread.
            hal_trace("ioproc_start_attempt", {"aggregate_id": self._aggregate_id})
            status = int(_CA.AudioDeviceStart(self._aggregate_id, self._proc_id))
            if status != 0:
                hal_trace(
                    "ioproc_start_failed",
                    {"aggregate_id": self._aggregate_id, "raw_status": status},
                )
                log_event(
                    logger,
                    "ioproc_start_failed",
                    {"aggregate_id": self._aggregate_id, "raw_status": status},
                    level=logging.ERROR,
                )
                # Rollback STEP 1. Best-effort destroy; any error there
                # is logged but does not override the original failure.
                try:
                    drop_status = int(
                        _CA.AudioDeviceDestroyIOProcID(
                            self._aggregate_id, self._proc_id
                        )
                    )
                    hal_trace(
                        "ioproc_destroy_after_start_failure",
                        {"raw_status": drop_status},
                    )
                except Exception as e:
                    log_event(
                        logger,
                        "ioproc_destroy_after_start_failure_exception",
                        {"error": repr(e)},
                        level=logging.ERROR,
                    )
                self._proc_id = None
                self._c_ioproc = None
                raise AggregateCaptureError(
                    f"AudioDeviceStart status={status}",
                    raw_status=status,
                )
            hal_trace("ioproc_start_ok", {"aggregate_id": self._aggregate_id})

    def stop(self) -> None:
        with self._lifecycle_lock:
            if self._proc_id is None:
                return  # idempotent

            # STEP 1: stop the audio thread. HAL guarantees no callback
            # is invoked after this returns 0 — we rely on that to read
            # counters without a race.
            hal_trace("ioproc_stop_attempt", {"aggregate_id": self._aggregate_id})
            try:
                status = int(_CA.AudioDeviceStop(self._aggregate_id, self._proc_id))
            except Exception as e:
                log_event(
                    logger,
                    "ioproc_stop_exception",
                    {"error": repr(e)},
                    level=logging.ERROR,
                )
                hal_trace("ioproc_stop_exception", {"error": repr(e)})
                status = -1
            if status != 0:
                # Non-zero stop is recoverable from our side: we still
                # destroy the IOProcID and surface the status. HAL may
                # still be delivering callbacks in this case — counters
                # below are best-effort.
                log_event(
                    logger,
                    "ioproc_stop_nonzero",
                    {"raw_status": status},
                    level=logging.WARNING,
                )
                hal_trace("ioproc_stop_nonzero", {"raw_status": status})
            else:
                hal_trace("ioproc_stop_ok", {})

            # STEP 2: read counters (final-consistent now that HAL is quiet).
            snapshot = self.stats()
            hal_trace("ioproc_last_callback", snapshot)
            log_event(logger, "ioproc_last_callback", snapshot)

            # STEP 3: destroy the IOProcID. HAL releases its hold on
            # the C trampoline only after this returns.
            hal_trace("ioproc_destroy_attempt", {"aggregate_id": self._aggregate_id})
            try:
                d_status = int(
                    _CA.AudioDeviceDestroyIOProcID(self._aggregate_id, self._proc_id)
                )
            except Exception as e:
                log_event(
                    logger,
                    "ioproc_destroy_exception",
                    {"error": repr(e)},
                    level=logging.ERROR,
                )
                hal_trace("ioproc_destroy_exception", {"error": repr(e)})
                d_status = -1
            if d_status == 0:
                hal_trace("ioproc_destroy_ok", {})
            else:
                hal_trace("ioproc_destroy_failed", {"raw_status": d_status})
                log_event(
                    logger,
                    "ioproc_destroy_failed",
                    {"raw_status": d_status},
                    level=logging.WARNING,
                )

            # STEP 4: clear references — only now is it safe to let the
            # trampoline be GC'd.
            self._proc_id = None
            self._c_ioproc = None

    def get_queue(self) -> "queue.Queue[np.ndarray]":
        return self._queue

    def stats(self) -> dict[str, Any]:
        return {
            "callbacks_total": self._callbacks_total,
            "dropped_blocks": self._dropped_blocks,
            "callback_exceptions": self._callback_exceptions,
            "unexpected_layout_count": self._unexpected_layout_count,
            "last_block_frames": self._last_block_frames,
            "first_callback_logged": self._first_callback_logged,
            "last_layout": dict(self._last_layout) if self._last_layout else None,
        }

    # --- IOProc callback ----------------------------------------------

    def _py_ioproc(
        self,
        in_device: int,
        in_now: int,             # AudioTimeStamp* — opaque, ignored
        in_input_data,           # POINTER(AudioBufferList)
        in_input_time: int,      # AudioTimeStamp* — opaque, ignored
        out_output_data,         # POINTER(AudioBufferList) — capture-only,
                                 # NEVER read, NEVER written. Writing here
                                 # would route audio to the speakers.
        in_output_time: int,     # AudioTimeStamp* — opaque, ignored
        in_client_data: int,     # opaque
    ) -> int:
        try:
            self._callbacks_total += 1
            bl = in_input_data.contents
            nbufs = int(bl.mNumberBuffers)

            if not self._first_callback_logged:
                self._first_callback_logged = True
                self._log_first_callback(bl, nbufs)

            if nbufs == 1:
                mono = self._mixdown_interleaved(bl.mBuffers[0])
            elif nbufs == 2:
                mono = self._mixdown_split(bl)
            else:
                self._unexpected_layout_count += 1
                mono = self._mixdown_interleaved(bl.mBuffers[0])

            self._last_block_frames = int(mono.size)
            if mono.size > 0:
                try:
                    self._queue.put_nowait(mono)
                except queue.Full:
                    self._dropped_blocks += 1
        except BaseException:
            # Audio-thread MUST NOT propagate exceptions to HAL — that
            # tears down the entire CoreAudio context. BaseException
            # (not just Exception) because we even need to swallow
            # KeyboardInterrupt / SystemExit on this thread.
            self._callback_exceptions += 1
        return 0  # noErr — must always be returned

    # --- mixdown helpers (private) ------------------------------------

    def _mixdown_interleaved(self, buf: AudioBuffer) -> np.ndarray:
        chans = int(buf.mNumberChannels)
        nbytes = int(buf.mDataByteSize)
        if chans == 0 or nbytes == 0 or not buf.mData:
            return np.empty(0, dtype=np.int16)
        n_frames = nbytes // (chans * 4)  # float32
        if n_frames == 0:
            return np.empty(0, dtype=np.int16)
        floats = n_frames * chans
        arr = np.frombuffer(
            (ctypes.c_float * floats).from_address(buf.mData),
            dtype=np.float32,
            count=floats,
        ).reshape(n_frames, chans)
        if chans == 1:
            mono_f = arr[:, 0]
        else:
            if chans > 2:
                self._unexpected_layout_count += 1
            mono_f = (arr[:, 0] + arr[:, 1]) * 0.5
        return np.clip(mono_f * 32767.0, -32768, 32767).astype(np.int16)

    def _mixdown_split(self, bl: AudioBufferList) -> np.ndarray:
        # Index past mBuffers[0]: the field is declared (AudioBuffer*1)
        # but the real array length is mNumberBuffers. Take the address
        # of the declared field and reinterpret as (AudioBuffer * 2).
        bufs = (AudioBuffer * 2).from_address(ctypes.addressof(bl.mBuffers))
        b0, b1 = bufs[0], bufs[1]
        if not b0.mData or not b1.mData:
            return np.empty(0, dtype=np.int16)
        n_l = int(b0.mDataByteSize) // 4
        n_r = int(b1.mDataByteSize) // 4
        n = min(n_l, n_r)
        if n == 0:
            return np.empty(0, dtype=np.int16)
        l = np.frombuffer(
            (ctypes.c_float * n).from_address(b0.mData),
            dtype=np.float32, count=n,
        )
        r = np.frombuffer(
            (ctypes.c_float * n).from_address(b1.mData),
            dtype=np.float32, count=n,
        )
        mono_f = (l + r) * 0.5
        return np.clip(mono_f * 32767.0, -32768, 32767).astype(np.int16)

    def _log_first_callback(self, bl: AudioBufferList, nbufs: int) -> None:
        b0 = bl.mBuffers[0]
        layout: dict[str, Any] = {
            "n_buffers": nbufs,
            "b0_channels": int(b0.mNumberChannels),
            "b0_bytes": int(b0.mDataByteSize),
            "sample_rate": self.SAMPLE_RATE,
        }
        if nbufs >= 2:
            try:
                bufs = (AudioBuffer * 2).from_address(ctypes.addressof(bl.mBuffers))
                layout["b1_channels"] = int(bufs[1].mNumberChannels)
                layout["b1_bytes"] = int(bufs[1].mDataByteSize)
            except Exception:
                layout["b1_channels"] = None
                layout["b1_bytes"] = None
        self._last_layout = layout
        hal_trace("ioproc_first_callback", layout)
