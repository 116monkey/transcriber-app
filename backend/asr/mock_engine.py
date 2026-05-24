"""Mock ASR engine — state-machine harness, NOT a fake diarizer.

NOTE: mock-produced TranscriptDocuments intentionally have
processing.diarization=None (the schema default) regardless of any
job-level diarization params. Real path (queue_manager._run_job)
always emits DiarizationOn or DiarizationOff. Do not "fix" this to
fake-diarize — losing the None marker would make mock-transcripts
indistinguishable from real ones in downstream tests.
"""

from __future__ import annotations

import asyncio
import hashlib
import random
import time
from pathlib import Path

from .transcript_schema import (
    ModelPreset,
    ProcessingMetadata,
    Segment,
    SourceMedia,
    TranscriptDocument,
)

_VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}


def _sha256_of_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _media_type_for(path: Path) -> str:
    return "video" if path.suffix.lower() in _VIDEO_EXTENSIONS else "audio"


async def transcribe(
    input_path: Path,
    *,
    job_id: str,
    language: str,
    preset: ModelPreset,
) -> TranscriptDocument:
    started_at = time.monotonic()
    sleep_seconds = random.uniform(2.0, 5.0)
    await asyncio.sleep(sleep_seconds)

    segment_count = random.randint(3, 5)
    segments: list[Segment] = []
    for i in range(segment_count):
        segments.append(
            Segment(
                id=i,
                start=float(i * 3),
                end=float(i * 3 + 3),
                speaker=None,
                text=f"Это тестовый сегмент номер {i + 1}",
            )
        )

    sha256 = await asyncio.to_thread(_sha256_of_file, input_path)

    processing_time = time.monotonic() - started_at
    full_text = " ".join(s.text for s in segments)

    return TranscriptDocument(
        job_id=job_id,
        source_media=SourceMedia(
            original_filename=input_path.name,
            media_type=_media_type_for(input_path),  # type: ignore[arg-type]
            duration_seconds=None,
            sha256=sha256,
            is_dual_channel_recording=False,
        ),
        speaker_display_names={},
        processing=ProcessingMetadata(
            engine="mock",
            model_preset=preset,
            model_name="mock-engine",
            device="mock",
            language=language,
            vad=None,
            leakage_filter_applied=False,
            processing_time_seconds=processing_time,
        ),
        segments=segments,
        full_text=full_text,
    )
