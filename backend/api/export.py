from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from ..asr.markdown_export import render_markdown
from ..asr.transcript_schema import TranscriptDocument, load_transcript
from ..core import storage
from ..core.atomic_io import atomic_write_text
from ..core.queue_manager import QueueManager

router = APIRouter()


class SaveMarkdownRequest(BaseModel):
    target_path: str = Field(min_length=1)


class SaveMarkdownResponse(BaseModel):
    target_path: str       # absolute, resolved
    bytes_written: int


def _get_manager(request: Request) -> QueueManager:
    manager: QueueManager | None = getattr(request.app.state, "queue_manager", None)
    if manager is None:
        raise HTTPException(status_code=500, detail="queue_manager_not_initialized")
    return manager


def _resolve_transcript_file(manager: QueueManager, job_id: str) -> Path:
    """404 with unified detail across all three "no transcript" cases:
    job missing, job has no transcript_path, file at transcript_path
    gone. Same wording as PATCH endpoint in api/transcripts.py."""
    job = manager.get_job(job_id)
    if job is None or not job.transcript_path:
        raise HTTPException(status_code=404, detail="transcript_not_found")
    transcript_file = storage.get_app_dir() / job.transcript_path
    if not transcript_file.exists():
        raise HTTPException(status_code=404, detail="transcript_not_found")
    return transcript_file


@router.get(
    "/export/{job_id}/markdown",
    response_class=PlainTextResponse,
    status_code=status.HTTP_200_OK,
)
async def export_markdown(job_id: str, request: Request) -> str:
    manager = _get_manager(request)
    transcript_file = _resolve_transcript_file(manager, job_id)
    doc = load_transcript(transcript_file)
    return render_markdown(doc)


@router.get(
    "/export/{job_id}/json",
    response_model=TranscriptDocument,
    status_code=status.HTTP_200_OK,
)
async def export_json(job_id: str, request: Request) -> TranscriptDocument:
    manager = _get_manager(request)
    transcript_file = _resolve_transcript_file(manager, job_id)
    # Always returned through Pydantic — so v1 files come back as v2
    # (load_transcript applies _migrate_v1_to_v2 in-memory). The file
    # on disk stays as it was; the response is always v2-shaped.
    return load_transcript(transcript_file)


@router.post(
    "/export/{job_id}/save_markdown",
    response_model=SaveMarkdownResponse,
    status_code=status.HTTP_200_OK,
)
async def save_markdown(
    job_id: str,
    payload: SaveMarkdownRequest,
    request: Request,
) -> SaveMarkdownResponse:
    manager = _get_manager(request)
    transcript_file = _resolve_transcript_file(manager, job_id)
    doc = load_transcript(transcript_file)
    content = render_markdown(doc)

    target = Path(payload.target_path).expanduser().resolve()
    if not target.parent.exists():
        raise HTTPException(
            status_code=400,
            detail={
                "error": "parent_dir_not_found",
                "parent_dir": str(target.parent),
            },
        )

    try:
        bytes_written = atomic_write_text(target, content)
    except OSError as exc:
        raise HTTPException(
            status_code=500,
            detail={"error": "write_failed", "message": str(exc)},
        ) from exc

    return SaveMarkdownResponse(
        target_path=str(target),
        bytes_written=bytes_written,
    )
