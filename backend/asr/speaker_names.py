"""Speaker label rendering and persistence.

Per v4 architecture (docs/architecture-v4-diarization.md):

  - Raw labels are speaker_N / local_N / remote_N / you / remote / None.
  - Display names come from transcript.speaker_display_names (user
    overrides) or from DEFAULTS / numeric-suffix fallbacks here.
  - Renaming via UI persists into the same dict via update_speaker_name.

Validation that a speaker_id actually appears in the transcript belongs
to the API layer (backend/api/transcripts.py) so the HTTP response can
distinguish "no such transcript" (404) from "no such speaker in this
transcript" (400). This module trusts its inputs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from .transcript_schema import TranscriptDocument, load_transcript, save_transcript

DEFAULTS: Final[dict[str, str]] = {"you": "Вы", "remote": "Собеседник"}


def get_display_name(
    speaker_id: str | None,
    transcript: TranscriptDocument,
) -> str:
    if speaker_id is None:
        return ""
    custom = transcript.speaker_display_names.get(speaker_id)
    if custom:
        return custom
    if speaker_id in DEFAULTS:
        return DEFAULTS[speaker_id]
    if speaker_id.startswith("speaker_"):
        return f"Спикер {speaker_id.split('_', 1)[1]}"
    if speaker_id.startswith("local_"):
        return f"Локальный {speaker_id.split('_', 1)[1]}"
    if speaker_id.startswith("remote_"):
        return f"Спикер {speaker_id.split('_', 1)[1]} (удалённый)"
    return speaker_id


def collect_speaker_ids(transcript: TranscriptDocument) -> set[str]:
    return {seg.speaker for seg in transcript.segments if seg.speaker is not None}


def update_speaker_name(
    transcript_path: Path,
    speaker_id: str,
    display_name: str,
) -> TranscriptDocument:
    """Set or clear a custom display name for one speaker_id.

    Empty or whitespace-only display_name removes the override
    (rendering falls back to DEFAULTS / "Спикер N" / etc.). Writes
    the whole TranscriptDocument back atomically via save_transcript.
    """
    doc = load_transcript(transcript_path)
    name = display_name.strip()
    new_names = dict(doc.speaker_display_names)
    if name:
        new_names[speaker_id] = name
    else:
        new_names.pop(speaker_id, None)
    updated = doc.model_copy(update={"speaker_display_names": new_names})
    save_transcript(updated, transcript_path)
    return updated
