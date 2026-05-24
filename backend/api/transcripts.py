from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from ..asr.speaker_names import (
    collect_speaker_ids,
    update_speaker_name,
)
from ..asr.transcript_schema import load_transcript
from ..core import storage
from ..core.queue_manager import QueueManager

router = APIRouter()


# Known limitation: no per-job locking. Concurrent PATCH on the same
# job_id is last-write-wins on speaker_display_names. Atomicity of the
# JSON file itself is guaranteed by save_transcript's tempfile +
# os.replace pattern — readers always see either the prior or the new
# complete document, never a half-written one. Acceptable for a
# single-user desktop app; revisit if multi-user enters the picture.


class PatchSpeakerNameRequest(BaseModel):
    speaker_id: str = Field(min_length=1)
    display_name: str   # empty string = clear the custom override


class PatchSpeakerNameResponse(BaseModel):
    speaker_display_names: dict[str, str]


def _get_manager(request: Request) -> QueueManager:
    manager: QueueManager | None = getattr(request.app.state, "queue_manager", None)
    if manager is None:
        raise HTTPException(status_code=500, detail="queue_manager_not_initialized")
    return manager


@router.patch(
    "/transcripts/{job_id}/speaker-name",
    response_model=PatchSpeakerNameResponse,
    status_code=status.HTTP_200_OK,
)
async def patch_speaker_name(
    job_id: str,
    payload: PatchSpeakerNameRequest,
    request: Request,
) -> PatchSpeakerNameResponse:
    manager = _get_manager(request)
    job = manager.get_job(job_id)
    if job is None or not job.transcript_path:
        raise HTTPException(status_code=404, detail="transcript_not_found")
    transcript_file = storage.get_app_dir() / job.transcript_path
    if not transcript_file.exists():
        raise HTTPException(status_code=404, detail="transcript_not_found")

    doc = load_transcript(transcript_file)
    valid_ids = collect_speaker_ids(doc)

    # Strict validation (B): speaker_id MUST be one of the labels that
    # actually appears in segments, regardless of whether display_name
    # is being set or cleared. A typo'd speaker_id during clear is
    # caught here instead of silently no-op'ing.
    if payload.speaker_id not in valid_ids:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "speaker_id_not_in_transcript",
                "speaker_id": payload.speaker_id,
                "valid_ids": sorted(valid_ids),
            },
        )

    updated = update_speaker_name(
        transcript_file, payload.speaker_id, payload.display_name
    )
    return PatchSpeakerNameResponse(
        speaker_display_names=updated.speaker_display_names
    )
