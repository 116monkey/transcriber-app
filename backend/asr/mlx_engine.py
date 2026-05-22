"""MLX Whisper transcription engine with VAD-driven per-segment slicing.

For each SpeechSegment from VAD we cut a slice of the source WAV via ffmpeg,
call mlx_whisper.transcribe on the slice with conservative anti-hallucination
defaults, and shift returned segment timestamps back onto the original audio
timeline by adding the slice's start offset. If no VAD segments are provided,
we transcribe the whole file in one pass.

clip_timestamps= on mlx_whisper.transcribe is intentionally NOT used: its
behavior varies across mlx-whisper versions, and per-segment slicing is
debuggable and version-agnostic. mlx_whisper caches the loaded model
internally so repeated calls share the same warm model.
"""

from __future__ import annotations

import asyncio
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from ..core.logging_setup import get_logger, log_event
from .model_policy import is_model_in_cache
from .vad import SpeechSegment

logger = get_logger("asr.mlx")

TEMPERATURE = 0.0
COMPRESSION_RATIO_THRESHOLD = 2.4


@dataclass(frozen=True)
class TranscribedSegment:
    start: float
    end: float
    text: str


class ModelNotInCacheError(Exception):
    def __init__(self, model_id: str) -> None:
        super().__init__(
            f"model_not_in_cache: {model_id}. Run POST /models/install with the preset first."
        )
        self.model_id = model_id


class MlxTranscribeError(Exception):
    pass


def _slice_wav(ffmpeg_path: str, source: Path, start: float, end: float, dest: Path) -> None:
    duration = max(0.0, end - start)
    if duration <= 0:
        raise MlxTranscribeError(f"invalid_slice: start={start} end={end}")
    cmd = [
        ffmpeg_path,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{start:.3f}",
        "-i",
        str(source),
        "-t",
        f"{duration:.3f}",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        str(dest),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600.0, check=False)
    if proc.returncode != 0:
        raise MlxTranscribeError(
            f"slice_failed_{proc.returncode}: {(proc.stderr or '').strip()[-300:]}"
        )


def _transcribe_one(
    audio_path: Path,
    *,
    language: str,
    model_id: str,
) -> list[TranscribedSegment]:
    import mlx_whisper

    result = mlx_whisper.transcribe(
        str(audio_path),
        path_or_hf_repo=model_id,
        language=language,
        word_timestamps=True,
        temperature=TEMPERATURE,
        compression_ratio_threshold=COMPRESSION_RATIO_THRESHOLD,
        verbose=False,
    )
    segments = result.get("segments") or []
    out: list[TranscribedSegment] = []
    for s in segments:
        text = (s.get("text") or "").strip()
        if not text:
            continue
        out.append(
            TranscribedSegment(
                start=float(s.get("start", 0.0)),
                end=float(s.get("end", 0.0)),
                text=text,
            )
        )
    return out


class MlxTranscriber:
    def __init__(self, ffmpeg_path: str) -> None:
        self._ffmpeg_path = ffmpeg_path

    async def transcribe(
        self,
        audio_path: Path,
        *,
        language: str,
        model_id: str,
        speech_segments: list[SpeechSegment] | None = None,
        job_id: str | None = None,
    ) -> list[TranscribedSegment]:
        if not is_model_in_cache(model_id):
            raise ModelNotInCacheError(model_id)

        started = time.monotonic()
        log_event(
            logger,
            "mlx_transcribe_start",
            {
                "job_id": job_id,
                "model_id": model_id,
                "audio_path": str(audio_path),
                "speech_segments": len(speech_segments) if speech_segments else 0,
            },
        )

        if not speech_segments:
            results = await asyncio.to_thread(
                _transcribe_one, audio_path, language=language, model_id=model_id
            )
        else:
            results = await asyncio.to_thread(
                self._transcribe_per_segment,
                audio_path,
                language,
                model_id,
                speech_segments,
            )

        elapsed = time.monotonic() - started
        log_event(
            logger,
            "mlx_transcribe_complete",
            {
                "job_id": job_id,
                "model_id": model_id,
                "segments_count": len(results),
                "elapsed_s": round(elapsed, 3),
            },
        )
        return results

    def _transcribe_per_segment(
        self,
        audio_path: Path,
        language: str,
        model_id: str,
        speech_segments: list[SpeechSegment],
    ) -> list[TranscribedSegment]:
        out: list[TranscribedSegment] = []
        with tempfile.TemporaryDirectory(prefix="mlx-slice-") as tmpdir:
            tmp_root = Path(tmpdir)
            for idx, seg in enumerate(speech_segments):
                slice_path = tmp_root / f"slice_{idx:05d}.wav"
                _slice_wav(self._ffmpeg_path, audio_path, seg.start, seg.end, slice_path)
                slice_segments = _transcribe_one(
                    slice_path, language=language, model_id=model_id
                )
                for s in slice_segments:
                    out.append(
                        TranscribedSegment(
                            start=s.start + seg.start,
                            end=s.end + seg.start,
                            text=s.text,
                        )
                    )
        out.sort(key=lambda s: s.start)
        return out
