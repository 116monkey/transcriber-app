"""Voice diarization via Resemblyzer + sklearn AgglomerativeClustering.

Per v4 architecture (docs/architecture-v4-diarization.md, "Алгоритм"):
windows of 1.6s with 0.4s overlap (hop 1.2s) over each VAD speech
segment; per-window 256-d voice embedding from Resemblyzer;
agglomerative clustering with cosine distance, average linkage;
majority-vote each speech segment back to a cluster_id.

This module returns raw cluster ids only (0, 1, 2, ...). Mapping to
v4 speaker labels (speaker_N / local_N / remote_N) is the job of
speaker_assignment.py — it has the scenario context to pick the right
prefix and to keep ids stable across channels.

The Resemblyzer model file (pretrained.pt, ~17 MB) ships inside the
resemblyzer wheel — no network call at load time. We force device=cpu
on Apple Silicon because Resemblyzer's MPS path has known regressions.

Resemblyzer and sklearn are imported lazily on the first diarize()
call so importing this module costs nothing at backend startup.
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

import numpy as np

from ..core.logging_setup import get_logger, log_event
from .vad import SpeechSegment

logger = get_logger("asr.diarization")


@dataclass(frozen=True)
class SpeakerSegment:
    start: float
    end: float
    cluster_id: int


class DiarizationError(Exception):
    pass


@dataclass(frozen=True)
class _WindowSpec:
    seg_idx: int
    start: float
    end: float


class DiarizationProcessor:
    SAMPLE_RATE = 16000
    WINDOW_SECONDS = 1.6
    WINDOW_HOP_SECONDS = 1.2  # = WINDOW_SECONDS - 0.4 overlap
    MIN_WINDOW_SECONDS = 0.4
    DEFAULT_DISTANCE_THRESHOLD = 0.65

    def __init__(self) -> None:
        self._encoder = None
        self._encoder_lock = Lock()

    def _get_encoder(self):
        if self._encoder is None:
            with self._encoder_lock:
                if self._encoder is None:
                    from resemblyzer import VoiceEncoder

                    started = time.monotonic()
                    self._encoder = VoiceEncoder(device="cpu")
                    log_event(
                        logger,
                        "voice_encoder_loaded",
                        {
                            "elapsed_s": round(time.monotonic() - started, 3),
                            "device": "cpu",
                        },
                    )
        return self._encoder

    def diarize(
        self,
        audio_path: Path,
        speech_segments: list[SpeechSegment],
        n_speakers: int | None = None,
        *,
        job_id: str | None = None,
    ) -> list[SpeakerSegment]:
        import soundfile as sf

        started = time.monotonic()

        if not speech_segments:
            self._log_complete(
                job_id, audio_path, n_speakers,
                n_found=0, n_in=0, n_out=0, n_windows=0,
                elapsed=time.monotonic() - started,
            )
            return []

        samples, sr = sf.read(str(audio_path), dtype="float32", always_2d=False)
        if sr != self.SAMPLE_RATE:
            raise DiarizationError(
                f"expected_{self.SAMPLE_RATE}hz_got_{sr}hz"
            )
        if samples.ndim > 1:
            samples = samples.mean(axis=1)
        total_samples = samples.shape[0]

        windows = self._build_windows(speech_segments)

        if not windows:
            # All segments shorter than MIN_WINDOW_SECONDS — collapse to one
            # cluster. This isn't expected (VAD's min_speech_duration_ms is
            # 300ms and MIN_WINDOW is 400ms, so most short fragments get
            # filtered upstream), but guard so we never raise.
            self._log_complete(
                job_id, audio_path, n_speakers,
                n_found=1, n_in=len(speech_segments),
                n_out=len(speech_segments), n_windows=0,
                elapsed=time.monotonic() - started,
            )
            return [SpeakerSegment(s.start, s.end, 0) for s in speech_segments]

        embeddings = self._embed_windows(windows, samples, total_samples)
        labels = self._cluster(embeddings, n_speakers)
        out = self._assign_clusters(speech_segments, windows, labels)

        n_found = len({int(label) for label in labels})
        self._log_complete(
            job_id, audio_path, n_speakers,
            n_found=n_found, n_in=len(speech_segments),
            n_out=len(out), n_windows=len(windows),
            elapsed=time.monotonic() - started,
        )
        return out

    def _build_windows(
        self, speech_segments: list[SpeechSegment]
    ) -> list[_WindowSpec]:
        windows: list[_WindowSpec] = []
        for seg_idx, seg in enumerate(speech_segments):
            t = seg.start
            while t < seg.end:
                w_start = t
                w_end = min(t + self.WINDOW_SECONDS, seg.end)
                if (w_end - w_start) >= self.MIN_WINDOW_SECONDS:
                    windows.append(_WindowSpec(seg_idx, w_start, w_end))
                t += self.WINDOW_HOP_SECONDS
        return windows

    def _embed_windows(
        self,
        windows: list[_WindowSpec],
        samples: np.ndarray,
        total_samples: int,
    ) -> np.ndarray:
        encoder = self._get_encoder()
        embeddings = np.empty((len(windows), 256), dtype=np.float32)
        for i, w in enumerate(windows):
            s0 = max(0, int(round(w.start * self.SAMPLE_RATE)))
            s1 = min(total_samples, int(round(w.end * self.SAMPLE_RATE)))
            slice_ = samples[s0:s1]
            embeddings[i] = encoder.embed_utterance(slice_)
        return embeddings

    def _cluster(
        self, embeddings: np.ndarray, n_speakers: int | None
    ) -> np.ndarray:
        # AgglomerativeClustering requires n_samples >= 2; single-window
        # case bypasses sklearn entirely.
        if embeddings.shape[0] == 1:
            return np.array([0], dtype=int)

        from sklearn.cluster import AgglomerativeClustering

        if n_speakers is not None and n_speakers >= 1:
            k = min(n_speakers, embeddings.shape[0])
            clusterer = AgglomerativeClustering(
                n_clusters=k, metric="cosine", linkage="average"
            )
        else:
            clusterer = AgglomerativeClustering(
                n_clusters=None,
                distance_threshold=self.DEFAULT_DISTANCE_THRESHOLD,
                metric="cosine",
                linkage="average",
            )
        return clusterer.fit_predict(embeddings)

    def _assign_clusters(
        self,
        speech_segments: list[SpeechSegment],
        windows: list[_WindowSpec],
        labels: np.ndarray,
    ) -> list[SpeakerSegment]:
        per_segment: dict[int, list[int]] = {}
        for w, label in zip(windows, labels):
            per_segment.setdefault(w.seg_idx, []).append(int(label))

        out: list[SpeakerSegment] = []
        for idx, seg in enumerate(speech_segments):
            votes = per_segment.get(idx)
            cid = Counter(votes).most_common(1)[0][0] if votes else 0
            out.append(SpeakerSegment(start=seg.start, end=seg.end, cluster_id=cid))
        return out

    def _log_complete(
        self,
        job_id: str | None,
        audio_path: Path,
        n_speakers_hint: int | None,
        *,
        n_found: int,
        n_in: int,
        n_out: int,
        n_windows: int,
        elapsed: float,
    ) -> None:
        log_event(
            logger,
            "diarization_complete",
            {
                "job_id": job_id,
                "audio_path": str(audio_path),
                "n_speakers_hint": n_speakers_hint,
                "n_speakers_found": n_found,
                "n_segments_in": n_in,
                "n_segments_out": n_out,
                "n_windows": n_windows,
                "processing_time_seconds": round(elapsed, 3),
            },
        )
