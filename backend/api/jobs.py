from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from ..asr.transcript_schema import TranscriptDocument
from ..core import storage
from ..core.queue_manager import FailureReason, Job, JobState, QueueManager

router = APIRouter()


class CreateJobRequest(BaseModel):
    file_path: str
    language: str = "ru"
    preset: Literal["fast", "balanced", "max_quality"] = "balanced"


class CreateJobResponse(BaseModel):
    job_id: str
    state: JobState


class JobSummary(BaseModel):
    job_id: str
    state: JobState
    failure_reason: FailureReason | None = None
    original_filename: str
    language: str
    preset: str
    created_at: str
    updated_at: str
    error_message: str | None = None


class JobListResponse(BaseModel):
    jobs: list[JobSummary]


class JobDetail(JobSummary):
    file_path: str
    transcript_path: str | None = None
    transcript: TranscriptDocument | None = None


def _summary_from_job(job: Job) -> JobSummary:
    return JobSummary(
        job_id=job.id,
        state=job.state,
        failure_reason=job.failure_reason,
        original_filename=job.original_filename,
        language=job.language,
        preset=job.preset,
        created_at=job.created_at,
        updated_at=job.updated_at,
        error_message=job.error_message,
    )


def _detail_from_job(job: Job) -> JobDetail:
    transcript: TranscriptDocument | None = None
    if job.state == "completed" and job.transcript_path:
        transcript_file = storage.get_app_dir() / job.transcript_path
        if transcript_file.exists():
            try:
                with transcript_file.open("r", encoding="utf-8") as f:
                    transcript = TranscriptDocument.model_validate(json.load(f))
            except (json.JSONDecodeError, ValueError):
                transcript = None
    summary = _summary_from_job(job)
    return JobDetail(
        **summary.model_dump(),
        file_path=job.file_path,
        transcript_path=job.transcript_path,
        transcript=transcript,
    )


def _get_manager(request: Request) -> QueueManager:
    manager: QueueManager | None = getattr(request.app.state, "queue_manager", None)
    if manager is None:
        raise HTTPException(status_code=500, detail="queue_manager_not_initialized")
    return manager


@router.post("/jobs", response_model=CreateJobResponse, status_code=status.HTTP_201_CREATED)
async def create_job(payload: CreateJobRequest, request: Request) -> CreateJobResponse:
    src = Path(payload.file_path).expanduser()
    if not src.is_file():
        raise HTTPException(status_code=404, detail="file_not_found")
    try:
        copied = storage.safe_copy_to_inputs(src)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"copy_failed: {exc}") from exc

    manager = _get_manager(request)
    job = await manager.submit(copied, payload.language, payload.preset)
    return CreateJobResponse(job_id=job.id, state=job.state)


@router.get("/jobs", response_model=JobListResponse)
def list_jobs(request: Request) -> JobListResponse:
    manager = _get_manager(request)
    return JobListResponse(jobs=[_summary_from_job(j) for j in manager.list_jobs()])


@router.get("/jobs/{job_id}", response_model=JobDetail)
def get_job(job_id: str, request: Request) -> JobDetail:
    manager = _get_manager(request)
    job = manager.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job_not_found")
    return _detail_from_job(job)


@router.delete("/jobs/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_job(job_id: str, request: Request) -> Response:
    manager = _get_manager(request)
    result = manager.delete_job(job_id)
    if result == "not_found":
        raise HTTPException(status_code=404, detail="job_not_found")
    if result == "active":
        job = manager.get_job(job_id)
        raise HTTPException(
            status_code=409,
            detail={"error": "job_active", "state": job.state if job else None},
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
