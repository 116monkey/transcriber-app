from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

TRANSCRIPT_VERSION = 2

_SPEAKER_PATTERN = re.compile(r"^(you|remote|local_\d+|remote_\d+|speaker_\d+)$")

MediaType = Literal["audio", "video", "recording"]
ModelPreset = Literal["fast", "balanced", "max_quality"]
Device = Literal["apple-silicon", "cpu", "mock"]


class SourceMedia(BaseModel):
    model_config = ConfigDict(extra="forbid")

    original_filename: str
    media_type: MediaType
    duration_seconds: float | None = None
    sha256: str | None = None
    is_dual_channel_recording: bool = False


class ProcessingMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    engine: str
    model_preset: ModelPreset
    model_name: str
    device: Device
    language: str
    vad: str | None = None
    leakage_filter_applied: bool = False
    processing_time_seconds: float
    speaker_display_names: dict[str, str] = Field(default_factory=dict)


class Segment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    start: float
    end: float
    speaker: str | None = None
    text: str

    @field_validator("speaker")
    @classmethod
    def _validate_speaker(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _SPEAKER_PATTERN.match(value):
            raise ValueError(
                f"speaker must match {_SPEAKER_PATTERN.pattern} or be null, got {value!r}"
            )
        return value


class TranscriptDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    transcript_version: Literal[2] = TRANSCRIPT_VERSION
    job_id: str
    source_media: SourceMedia
    processing: ProcessingMetadata
    segments: list[Segment]
    full_text: str


def save_transcript(doc: TranscriptDocument, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = doc.model_dump_json(indent=2)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def load_transcript(path: Path) -> TranscriptDocument:
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    return TranscriptDocument.model_validate(data)
