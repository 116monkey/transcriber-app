"""MicStream — sounddevice InputStream wrapper for the default mic.

Mirrors AggregateCapture's surface (start / stop / get_queue / stats /
device_name) so the recorder orchestrator can drive mic and system tap
through one shape.

This is NOT HAL — it's PortAudio via sounddevice. Events go through
log_event; hal_trace is reserved for the CoreAudio side.

Mono mixdown mirrors AggregateCapture (single source of truth):
    mono_f = block.mean(axis=1)               # float32, [-1, 1]
    int16  = np.clip(mono_f * 32767.0, -32768, 32767).astype(np.int16)
Identical clip/scale on both sides keeps numerical behavior matched
across L (mic) and R (system) before they reach the WAV writer.

Channels come from the default input's max_input_channels, capped at 2 —
NOT forced to 1, since some USB mics expose stereo and PortAudio rejects
a forced channels=1 mismatch on certain drivers. Branchless mean(axis=1)
collapses shape (n, 1) and (n, 2) identically, so there is no channels
branch. Cap at 2 prevents a >2-channel multi-input USB interface from
diluting the operator's voice across silent channels.

queue.Queue(maxsize=256) is BOUNDED on purpose. An unbounded queue would
make queue.Full unreachable and dropped_blocks dead — bounded surfaces
backpressure as a counter the operator can read.
"""
from __future__ import annotations

import logging
import queue
import threading
from typing import Any

import numpy as np
import sounddevice as sd

from ..core.logging_setup import get_logger, log_event

logger = get_logger("capture.mic_stream")


class MicStream:
    SAMPLE_RATE = 48000
    BLOCKSIZE = 1024
    QUEUE_MAXSIZE = 256

    def __init__(self) -> None:
        self._stream: sd.InputStream | None = None
        self._device_name: str = ""
        self._channels: int = 0

        self._queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=self.QUEUE_MAXSIZE)

        # Counters: written from the PortAudio callback thread, read from
        # main. int += 1 is GIL-atomic. After stop() returns, PortAudio
        # guarantees no further callbacks, so stats() is final-consistent.
        self._callbacks_total: int = 0
        self._dropped_blocks: int = 0
        self._overflow_count: int = 0
        self._callback_exceptions: int = 0
        self._last_block_frames: int = 0

        # Guards reentrant start()/stop() from the main thread.
        self._lifecycle_lock = threading.Lock()

    # --- public API ----------------------------------------------------

    @staticmethod
    def reinitialize_portaudio() -> None:
        """Force PortAudio to rescan the audio device topology.

        PortAudio snapshots the device list at initialization and never
        refreshes it. After a Bluetooth headset reconnects or switches
        profiles, the snapshot is stale and every InputStream open fails
        with PortAudioError -9986 until re-init — observed live
        2026-07-20 ("Pods Max": backend failed persistently while a
        fresh process opened the same mic instantly); before this
        existed, only a backend restart healed it.

        MUST NOT be called while any PortAudio stream is open. The only
        caller is the mic-retry path in api/recording.py, which runs
        when no recording is active. System capture uses direct
        CoreAudio IOProc, never PortAudio, so it cannot be affected.
        """
        sd._terminate()
        sd._initialize()

    def start(self) -> None:
        with self._lifecycle_lock:
            if self._stream is not None:
                raise RuntimeError("mic_stream_already_started")

            info = sd.query_devices(kind="input")
            self._device_name = str(info["name"])
            # Cap at 2: a stereo device gets (l+r)/2; a >2-channel device
            # (multi-input USB interface) would otherwise dilute the
            # operator's voice across silent channels in mean(axis=1).
            self._channels = min(int(info["max_input_channels"]), 2)

            log_event(
                logger,
                "mic_stream_start_attempt",
                {
                    "device_name": self._device_name,
                    "channels": self._channels,
                    "samplerate": self.SAMPLE_RATE,
                    "blocksize": self.BLOCKSIZE,
                },
            )

            stream = sd.InputStream(
                device=None,
                samplerate=self.SAMPLE_RATE,
                blocksize=self.BLOCKSIZE,
                channels=self._channels,
                dtype="float32",
                callback=self._on_block,
            )
            # InputStream(...) already opens the device (and triggers the
            # mic TCC prompt). If .start() raises, we still own a half-open
            # stream — stop()'s `_stream is None` guard would skip it and
            # leak the PortAudio handle. Close before re-raising.
            try:
                stream.start()
            except BaseException:
                stream.close()
                raise
            self._stream = stream

            log_event(
                logger,
                "mic_stream_started",
                {
                    "device_name": self._device_name,
                    "channels": self._channels,
                    "samplerate": self.SAMPLE_RATE,
                },
            )

    def stop(self) -> None:
        with self._lifecycle_lock:
            if self._stream is None:
                return  # idempotent

            try:
                self._stream.stop()
            except Exception as e:
                log_event(
                    logger,
                    "mic_stream_stop_exception",
                    {"error": repr(e)},
                    level=logging.WARNING,
                )
            try:
                self._stream.close()
            except Exception as e:
                log_event(
                    logger,
                    "mic_stream_close_exception",
                    {"error": repr(e)},
                    level=logging.WARNING,
                )
            self._stream = None

            # One summary line per recording, not per block — keeps the
            # log readable even under sustained overrun.
            if self._overflow_count > 0:
                log_event(
                    logger,
                    "mic_overflow",
                    {"overflow_count": self._overflow_count},
                    level=logging.WARNING,
                )

            log_event(logger, "mic_stream_stopped", self.stats())

    def get_queue(self) -> "queue.Queue[np.ndarray]":
        return self._queue

    def stats(self) -> dict[str, Any]:
        return {
            "callbacks_total": self._callbacks_total,
            "dropped_blocks": self._dropped_blocks,
            "overflow_count": self._overflow_count,
            "callback_exceptions": self._callback_exceptions,
            "last_block_frames": self._last_block_frames,
            "device_name": self._device_name,
            "channels": self._channels,
        }

    def device_name(self) -> str:
        return self._device_name

    # --- PortAudio callback -------------------------------------------

    def _on_block(
        self,
        indata: np.ndarray,
        frames: int,
        time_info: Any,
        status: sd.CallbackFlags,
    ) -> None:
        try:
            self._callbacks_total += 1
            if status.input_overflow:
                self._overflow_count += 1

            # Branchless: indata is shape (frames, channels) for both
            # channels==1 and channels==2; mean(axis=1) collapses both
            # to (frames,) without a special case. Explicit dtype pins
            # intent — input is already float32, this just makes it loud.
            mono_f = indata.mean(axis=1, dtype=np.float32)
            mono = np.clip(mono_f * 32767.0, -32768, 32767).astype(np.int16)

            self._last_block_frames = int(mono.size)
            if mono.size > 0:
                try:
                    self._queue.put_nowait(mono)
                except queue.Full:
                    self._dropped_blocks += 1
        except BaseException:
            # PortAudio callback thread MUST NOT propagate — that tears
            # down the stream. BaseException to also swallow
            # KeyboardInterrupt / SystemExit on this thread.
            self._callback_exceptions += 1
