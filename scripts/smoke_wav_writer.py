"""Round-trip smoke test for wav_writer.

Run manually:
    .venv/bin/python scripts/smoke_wav_writer.py

NOT part of CI — pytest infra for CoreAudio capture is out of scope
for v1. This script validates byte-level interleaving, one-shot head
silence on late R arrival, and tail padding on close().
"""
from __future__ import annotations

import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.capture.wav_writer import (  # noqa: E402
    DualChannelWavWriter,
    MonoWavWriter,
    SAMPLE_RATE,
)


def smoke_dual() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "dual.wav"
        w = DualChannelWavWriter(path)

        # L arrives in two blocks first.
        w.add_left(np.array([1, 2, 3, 4], dtype=np.int16))
        w.add_left(np.array([5, 6, 7, 8], dtype=np.int16))
        # R arrives LATE — head silence fills R's first 8 samples with 0
        # before [100, 101] is appended.
        w.add_right(np.array([100, 101], dtype=np.int16))
        # One more L block — flushes one more pair (9, 100).
        w.add_left(np.array([9], dtype=np.int16))
        # close() tail-pads L with one zero (R has one extra sample).
        frames, duration = w.close()

        assert frames == 10, f"expected 10 frames, got {frames}"

        with wave.open(str(path), "rb") as r:
            assert r.getnchannels() == 2
            assert r.getsampwidth() == 2
            assert r.getframerate() == SAMPLE_RATE
            raw = r.readframes(r.getnframes())

        pairs = np.frombuffer(raw, dtype=np.int16).reshape(-1, 2).tolist()
        expected = [
            [1, 0], [2, 0], [3, 0], [4, 0],
            [5, 0], [6, 0], [7, 0], [8, 0],
            [9, 100], [0, 101],
        ]
        assert pairs == expected, f"\n  got:      {pairs}\n  expected: {expected}"
        print(f"OK dual: 10 frames written, duration={duration*1000:.3f} ms")


def smoke_mono() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "mono.wav"
        w = MonoWavWriter(path)
        w.add_samples(np.array([10, 20, 30], dtype=np.int16))
        w.add_samples(np.array([40, 50], dtype=np.int16))
        samples, duration = w.close()
        assert samples == 5

        with wave.open(str(path), "rb") as r:
            assert r.getnchannels() == 1
            assert r.getsampwidth() == 2
            assert r.getframerate() == SAMPLE_RATE
            raw = r.readframes(r.getnframes())

        data = np.frombuffer(raw, dtype=np.int16).tolist()
        assert data == [10, 20, 30, 40, 50], f"got {data}"
        print(f"OK mono: 5 samples written, duration={duration*1000:.3f} ms")


def smoke_close_after_close_is_noop() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "double-close.wav"
        w = DualChannelWavWriter(path)
        w.add_left(np.array([1], dtype=np.int16))
        w.add_right(np.array([2], dtype=np.int16))
        f1, _ = w.close()
        f2, _ = w.close()
        # L precedes R → 1 head-silence sample + 1 tail-pad sample → 2 frames
        assert f1 == f2 == 2
        # Late add_left after close → silent no-op + counter.
        w.add_left(np.array([99, 99], dtype=np.int16))
        assert w.add_after_close_count() == 2
        print("OK guards: double-close idempotent, post-close add_* counted")


if __name__ == "__main__":
    smoke_dual()
    smoke_mono()
    smoke_close_after_close_is_noop()
    print("All smoke tests passed.")
