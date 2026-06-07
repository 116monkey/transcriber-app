"""Live mic smoke for MicStream (commit #5 — Phase 7).

Drains the queue for ~3s while the operator speaks into the default mic.
Asserts RMS > 50 — absolute floor; rooms always have some hum/noise so
even silent runs clear this trivially. A real failure (TCC denied, wrong
device, broken downmix) gives RMS ~ 0.

No TCC preflight: macOS prompts for Microphone access on first stream
open. If denied, sounddevice raises and we surface it via the try/finally.

Run:
    .venv/bin/python scripts/smoke_mic_stream.py
"""
from __future__ import annotations

import queue
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.capture.mic_stream import MicStream  # noqa: E402

SIGNAL_TARGET_SECONDS = 3.0
RMS_FLOOR = 50.0  # int16 RMS; ambient room noise alone clears this


def drain_for(q: "queue.Queue[np.ndarray]", seconds: float) -> list[np.ndarray]:
    chunks: list[np.ndarray] = []
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            chunks.append(q.get(timeout=0.05))
        except queue.Empty:
            pass
    while True:
        try:
            chunks.append(q.get_nowait())
        except queue.Empty:
            break
    return chunks


def rms_of(chunks: list[np.ndarray]) -> float:
    if not chunks:
        return 0.0
    # float64 accumulator: int16**2 can overflow int32 on long buffers.
    samples = np.concatenate(chunks).astype(np.float64)
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(samples ** 2)))


def main() -> int:
    mic = MicStream()
    try:
        mic.start()
        print(f"OK MicStream.start() device={mic.device_name()!r}")
        print(f"SPEAK INTO THE MIC for ~{SIGNAL_TARGET_SECONDS}s...")

        time.sleep(0.2)  # let PortAudio warm up before measuring
        chunks = drain_for(mic.get_queue(), SIGNAL_TARGET_SECONDS)
        samples = sum(c.size for c in chunks)
        signal_rms = rms_of(chunks)
        stats = mic.stats()
        print(
            f"SIGNAL: drained {samples} samples, "
            f"channels={stats['channels']}, RMS={signal_rms:.1f}"
        )
        print(f"stats() = {stats}")

        if signal_rms <= RMS_FLOOR:
            print(f"FAIL RMS {signal_rms:.1f} <= floor {RMS_FLOOR}")
            return 1
        if stats["dropped_blocks"] != 0:
            print(f"FAIL dropped_blocks={stats['dropped_blocks']}")
            return 1
        if stats["overflow_count"] != 0:
            print(f"FAIL overflow_count={stats['overflow_count']}")
            return 1

        print(f"OK RMS={signal_rms:.1f} > {RMS_FLOOR}; no drops, no overflow")
        return 0
    finally:
        mic.stop()
        print("OK MicStream.stop()")


if __name__ == "__main__":
    raise SystemExit(main())
