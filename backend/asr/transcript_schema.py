from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Annotated, Any, Literal, Union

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


class DiarizationOff(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: Literal[False] = False


class DiarizationOn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: Literal[True] = True
    engine: str = "resemblyzer + sklearn-agglomerative"
    n_speakers_hint: int | Literal["auto"] | None = None
    user_was_not_alone_in_room: bool = False
    processing_time_seconds: float = 0.0


# Discriminated union on `enabled`: when enabled=False the JSON shape is
# exactly {"enabled": false} with no engine/hint/was_not_alone/time
# fields, so downstream consumers can't mistake a default 0.0 time for
# a real measurement.
DiarizationMetadata = Annotated[
    Union[DiarizationOn, DiarizationOff],
    Field(discriminator="enabled"),
]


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
    diarization: DiarizationMetadata | None = None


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
    speaker_display_names: dict[str, str] = Field(default_factory=dict)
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


def _migrate_v1_to_v2(data: dict[str, Any]) -> dict[str, Any]:
    """In-memory migration from transcript_version=1 to v2.

    v1 (per docs/architecture.md) had no top-level speaker_display_names
    and no processing.diarization field. Fill both with defaults so the
    document validates against the v2 schema. The file on disk is NOT
    rewritten — caller must explicitly save_transcript() if persistence
    is desired (e.g. via PATCH speaker-name).
    """
    migrated = dict(data)
    migrated["transcript_version"] = 2
    migrated.setdefault("speaker_display_names", {})
    processing = dict(migrated.get("processing") or {})
    processing.setdefault("diarization", None)
    migrated["processing"] = processing
    return migrated


def load_transcript(path: Path) -> TranscriptDocument:
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if data.get("transcript_version") == 1:
        data = _migrate_v1_to_v2(data)
    return TranscriptDocument.model_validate(data)
