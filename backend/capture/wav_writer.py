"""48 kHz / 16-bit PCM WAV writers for the recorder.

DualChannelWavWriter — stereo, L=mic, R=system. Synchronizes the two
producer streams via two FIFOs:
- Per-channel deque[np.ndarray] accumulates int16 samples as they arrive.
- _flush writes min(L_avail, R_avail) interleaved frames; never pads on
  per-block jitter.
- Head silence (R arriving later than the first L, because STEP 2 starts
  mic before STEP 3 starts the IOProc) is filled in R EXACTLY ONCE, at
  the first add_right call, equal to the L samples already queued.
- Tail padding fills the short side with silence ONLY in close(); by
  definition one of the producers has stopped at that point and the
  pad represents real "the other source went quiet" time.

Invariant: frame[i] == (L[i], R[i]) is the same physical moment in time.
One sample of silence inserted into a channel == one sample of real gap
at that channel's source. Leakage filter relies on this exactly.

MonoWavWriter — 1-channel companion for in-person mode. No
synchronization, no padding — single producer, single FIFO write path.

Both writers are thread-safe (one Lock per instance). After close(),
late add_* calls become silent no-ops and increment add_after_close_count
so the recorder can surface drainage anomalies in diagnostics.
"""
from __future__ import annotations

import threading
import wave
from collections import deque
from pathlib import Path

import numpy as np

SAMPLE_RATE = 48000
SAMPLE_WIDTH_BYTES = 2  # 16-bit PCM

# Watchdog thresholds — read by the consumer loop, not by the writer
# itself. Defined here so consumers and the writer agree on the units.
WATCHDOG_GAP_WARN_SECONDS = 1.0
WATCHDOG_GAP_SAFETY_VALVE_SECONDS = 30.0


class DualChannelWavWriter:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._wave = wave.open(str(path), "wb")
        self._wave.setnchannels(2)
        self._wave.setsampwidth(SAMPLE_WIDTH_BYTES)
        self._wave.setframerate(SAMPLE_RATE)
        self._l_fifo: deque[np.ndarray] = deque()
        self._r_fifo: deque[np.ndarray] = deque()
        self._l_queued: int = 0
        self._r_queued: int = 0
        self._frames_written: int = 0
        self._head_silence_resolved: bool = False
        self._closed: bool = False
        self._add_after_close_count: int = 0

    def add_left(self, samples: np.ndarray) -> None:
        with self._lock:
            if self._closed:
                self._add_after_close_count += int(samples.size)
                return
            self._l_fifo.append(samples)
            self._l_queued += int(samples.size)
            self._flush_locked()

    def add_right(self, samples: np.ndarray) -> None:
        with self._lock:
            if self._closed:
                self._add_after_close_count += int(samples.size)
                return
            if not self._head_silence_resolved:
                pending_l = self._l_queued - self._r_queued
                if pending_l > 0:
                    self._r_fifo.appendleft(
                        np.zeros(pending_l, dtype=np.int16)
                    )
                    self._r_queued += pending_l
                self._head_silence_resolved = True
            self._r_fifo.append(samples)
            self._r_queued += int(samples.size)
            self._flush_locked()

    def queued_frames(self) -> tuple[int, int]:
        with self._lock:
            return (
                self._l_queued - self._frames_written,
                self._r_queued - self._frames_written,
            )

    def add_after_close_count(self) -> int:
        return self._add_after_close_count

    def close(self) -> tuple[int, float]:
        with self._lock:
            if self._closed:
                return self._frames_written, self._frames_written / SAMPLE_RATE
            self._closed = True
            self._flush_locked()
            # Tail pad the short side to match the long side: by close(),
            # one of the producers has definitively stopped, so the pad
            # represents real "that channel's source went quiet" time.
            if self._l_queued > self._r_queued:
                pad = np.zeros(self._l_queued - self._r_queued, dtype=np.int16)
                self._r_fifo.append(pad)
                self._r_queued += int(pad.size)
            elif self._r_queued > self._l_queued:
                pad = np.zeros(self._r_queued - self._l_queued, dtype=np.int16)
                self._l_fifo.append(pad)
                self._l_queued += int(pad.size)
            self._flush_locked()
            self._wave.close()
            return self._frames_written, self._frames_written / SAMPLE_RATE

    def _flush_locked(self) -> None:
        l_avail = self._l_queued - self._frames_written
        r_avail = self._r_queued - self._frames_written
        n = min(l_avail, r_avail)
        if n == 0:
            return
        l_buf = self._pop_exact(self._l_fifo, n)
        r_buf = self._pop_exact(self._r_fifo, n)
        interleaved = np.empty(n * 2, dtype=np.int16)
        interleaved[0::2] = l_buf
        interleaved[1::2] = r_buf
        self._wave.writeframes(interleaved.tobytes())
        self._frames_written += n

    @staticmethod
    def _pop_exact(fifo: "deque[np.ndarray]", n: int) -> np.ndarray:
        out = np.empty(n, dtype=np.int16)
        cursor = 0
        while cursor < n:
            head = fifo[0]
            remaining = n - cursor
            if head.size <= remaining:
                out[cursor:cursor + head.size] = head
                cursor += head.size
                fifo.popleft()
            else:
                out[cursor:cursor + remaining] = head[:remaining]
                fifo[0] = head[remaining:]
                cursor += remaining
        return out


class MonoWavWriter:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._wave = wave.open(str(path), "wb")
        self._wave.setnchannels(1)
        self._wave.setsampwidth(SAMPLE_WIDTH_BYTES)
        self._wave.setframerate(SAMPLE_RATE)
        self._samples_written: int = 0
        self._closed: bool = False
        self._add_after_close_count: int = 0

    def add_samples(self, samples: np.ndarray) -> None:
        with self._lock:
            if self._closed:
                self._add_after_close_count += int(samples.size)
                return
            self._wave.writeframes(samples.tobytes())
            self._samples_written += int(samples.size)

    def samples_written(self) -> int:
        return self._samples_written

    def add_after_close_count(self) -> int:
        return self._add_after_close_count

    def close(self) -> tuple[int, float]:
        with self._lock:
            if self._closed:
                return self._samples_written, self._samples_written / SAMPLE_RATE
            self._closed = True
            self._wave.close()
            return self._samples_written, self._samples_written / SAMPLE_RATE
