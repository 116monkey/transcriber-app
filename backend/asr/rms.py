"""RMS-energy helpers used by the leakage filter in speaker_assignment.

The leakage filter has to compare per-segment RMS between the L (mic)
and R (system) channels at the same time window. It's wasteful to
re-read a multi-megabyte WAV for every segment, so:

  - compute_rms_for_segments() loads the file once and reuses the
    array for every segment.
  - compute_rms_at() takes an optional cached_audio tuple so callers
    can share the same array across calls.

Window bounds are clipped to [0, len(samples)] so a segment that
starts slightly before t=0 or ends slightly after the WAV's end
(e.g. due to VAD padding) still returns a sensible RMS instead of
raising.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, Sequence

import numpy as np


class _HasTimeRange(Protocol):
    start: float
    end: float


def _load_mono_float32(wav_path: Path) -> tuple[np.ndarray, int]:
    import soundfile as sf

    data, sr = sf.read(str(wav_path), dtype="float32", always_2d=False)
    if data.ndim > 1:
        data = data.mean(axis=1)
    return data, int(sr)


def compute_rms_at(
    wav_path: Path,
    start: float,
    end: float,
    *,
    cached_audio: tuple[np.ndarray, int] | None = None,
) -> float:
    if cached_audio is None:
        samples, sr = _load_mono_float32(wav_path)
    else:
        samples, sr = cached_audio
    n = samples.shape[0]
    s0 = max(0, int(round(start * sr)))
    s1 = min(n, int(round(end * sr)))
    if s1 <= s0:
        return 0.0
    window = samples[s0:s1]
    # float64 accumulator avoids overflow on long windows of normalised float32
    return float(np.sqrt(np.mean(window.astype(np.float64) ** 2)))


def compute_rms_for_segments(
    wav_path: Path,
    segments: Sequence[_HasTimeRange],
) -> list[float]:
    if not segments:
        return []
    cached = _load_mono_float32(wav_path)
    return [
        compute_rms_at(wav_path, s.start, s.end, cached_audio=cached)
        for s in segments
    ]
