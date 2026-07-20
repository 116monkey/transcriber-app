"""REST surface for the Recorder singleton.

Maps RuntimeError strings from backend/capture/recorder.py 1:1 to HTTP
codes. recorder.py is closed (commit #6, NOT-TOUCH); the error-prefix
table below MUST be kept in sync manually if recorder.py ever changes
its raise strings:
    recorder_not_idle              -> 409
    recorder_already_stopping      -> 409
    recorder_not_recording         -> 409
    unknown_recording_mode         -> 400
    unknown_recording_mode_on_stop -> 500
TapError / ScreenRecordingPermissionError / AggregateCaptureError are
mapped by class — see except-ladder in start_recording. Subclass order
is load-bearing: ScreenRecordingPermissionError IS-A TapError
(tap_manager.py:81) and both IS-A RuntimeError, so the bare
RuntimeError ladder MUST sit at the bottom.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Literal

from sounddevice import PortAudioError

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel

from ..capture.base import RecorderStatus, RecordingMode
from ..capture.coreaudio_ioproc import AggregateCaptureError
from ..capture.mic_stream import MicStream
from ..capture.recorder import Recorder
from ..capture.tap_manager import ScreenRecordingPermissionError, TapError
from ..core import storage
from ..core.logging_setup import get_logger, log_event
from ..core.queue_manager import JobState, QueueManager

router = APIRouter()
logger = get_logger("api.recording")


# ---- Pydantic models -----------------------------------------------

ApiRecordingMode = Literal["online_meeting", "in_person_meeting"]


class StartRecordingRequest(BaseModel):
    mode: ApiRecordingMode


class StartRecordingResponse(BaseModel):
    recording_id: str
    mode: ApiRecordingMode
    file_path: str
    started_at: str


class StopRecordingResponse(BaseModel):
    recording_id: str
    file_path: str
    mode: ApiRecordingMode
    channels: int
    sample_rate: int
    duration_seconds: float
    job_id: str
    # "queued" when auto-confirm succeeded, "awaiting_confirmation" if it
    # was skipped (then the ConfirmationCard is the fallback path).
    job_state: JobState


class RecordingStatusResponse(BaseModel):
    state: Literal["idle", "setting_up", "recording", "stopping", "failed"]
    recording_id: str | None
    mode: ApiRecordingMode | None
    started_at: str | None
    duration_seconds: float
    sample_count: int
    file_path: str | None
    error: str | None


# ---- dependency getters --------------------------------------------


def _get_recorder(request: Request) -> Recorder:
    recorder: Recorder | None = getattr(request.app.state, "recorder", None)
    if recorder is None:
        raise HTTPException(status_code=500, detail="recorder_not_initialized")
    return recorder


def _get_manager(request: Request) -> QueueManager:
    manager: QueueManager | None = getattr(request.app.state, "queue_manager", None)
    if manager is None:
        raise HTTPException(status_code=500, detail="queue_manager_not_initialized")
    return manager


# ---- helpers -------------------------------------------------------


class _RecordingsDirUnavailable(Exception):
    """Custom recordings_dir from AppSettings is missing or not writable.

    Raised by _output_path_for() BEFORE any HAL work; mapped to HTTP
    503 in start_recording() so the renderer surfaces a Russian
    message in the standard `lastError` path (recording.py:185-247
    pattern).
    """

    def __init__(self, path: str, message: str) -> None:
        super().__init__(message)
        self.path = path
        self.message = message


def _now_filename_stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d_%H.%M.%S")


def _output_path_for(mode: RecordingMode) -> Path:
    """Resolve target dir + build a unique filename inside it.

    The default RECORDINGS_DIR is auto-created at backend boot by
    storage.ensure_app_dirs(); a custom dir (from AppSettings) MUST
    exist and be writable — we NEVER create it silently. A missing /
    non-writable dir raises _RecordingsDirUnavailable, mapped to 503 by
    start_recording() below.
    """
    effective_dir = storage.get_effective_recordings_dir()
    if not effective_dir.exists() or not effective_dir.is_dir():
        raise _RecordingsDirUnavailable(
            str(effective_dir),
            f"Папка для записей не найдена: {effective_dir}. "
            "Откройте Настройки и выберите существующую папку.",
        )
    if not os.access(str(effective_dir), os.W_OK):
        raise _RecordingsDirUnavailable(
            str(effective_dir),
            f"Папка для записей недоступна для записи: {effective_dir}. "
            "Откройте Настройки и выберите другую папку.",
        )
    modality = "online" if mode == RecordingMode.ONLINE_MEETING else "offline"
    name = f"{_now_filename_stamp()}_{modality}.wav"
    return storage.unique_path(effective_dir, name)


def _status_response(s: RecorderStatus) -> RecordingStatusResponse:
    return RecordingStatusResponse(
        state=s.state,
        recording_id=s.recording_id,
        mode=s.mode.value if s.mode else None,
        started_at=s.started_at,
        duration_seconds=s.duration_seconds,
        sample_count=s.sample_count,
        file_path=s.file_path,
        error=s.error,
    )


def _runtime_error_payload(exc: RuntimeError) -> tuple[int, dict]:
    """Map recorder.py RuntimeError strings to (http_code, body).

    Prefix-based parse — recorder.py raises 'prefix: detail'. The
    prefixes are part of the contract documented at the top of this
    module; if recorder.py ever changes them this function must be
    updated in lockstep.
    """
    msg = str(exc)
    prefix = msg.split(":", 1)[0]
    if prefix == "recorder_not_idle":
        state = msg.partition("state=")[2] or None
        return 409, {
            "error": "recorder_not_idle",
            "state": state,
            "message": "Запись уже идёт — сначала остановите её.",
        }
    if prefix == "recorder_already_stopping":
        return 409, {
            "error": "recorder_already_stopping",
            "message": "Запись уже останавливается, подождите пару секунд.",
        }
    if prefix == "recorder_not_recording":
        state = msg.partition("state=")[2] or None
        return 409, {
            "error": "recorder_not_recording",
            "state": state,
            "message": "Сейчас ничего не записывается.",
        }
    if prefix == "unknown_recording_mode":
        return 400, {"error": "unknown_recording_mode"}
    # Unknown RuntimeError — includes unknown_recording_mode_on_stop
    # (internal bug-guard) and any MicStream RuntimeError that escaped
    # rollback. 500 is correct: not the user's fault.
    return 500, {"error": "internal", "message": msg}


# ---- endpoints -----------------------------------------------------


# Bluetooth mics (AirPods et al.) flake on open with PortAudioError
# -9986 while they connect or switch audio profiles — observed twice on
# 2026-07-20, both healed by simply trying again. Delays between retry
# attempts, seconds; total worst-case start latency ≈ sum + 3 opens.
MIC_RETRY_DELAYS: tuple[float, ...] = (1.5, 3.0)


def _start_with_recovery(
    recorder: Recorder, output_path: Path, mode: RecordingMode
) -> None:
    """recorder.start() + auto-reset of "failed" + transient-mic retry.

    Before every attempt, a recorder parked in the terminal "failed"
    state is reset to "idle" (recorder.reset_failed). That recovers both
    from a previous request's failure (the stuck-in-failed bug) and from
    our own previous attempt in this loop. PortAudioError attempts are
    retried per MIC_RETRY_DELAYS; every other exception propagates
    immediately to the endpoint's except-ladder.
    """
    for attempt, delay in enumerate((0.0,) + MIC_RETRY_DELAYS):
        if delay:
            time.sleep(delay)
        if recorder.reset_failed():
            log_event(
                logger,
                "recording_start_auto_reset_failed_state",
                {"attempt": attempt},
            )
        try:
            recorder.start(output_path, mode)
            return
        except PortAudioError as exc:
            if attempt >= len(MIC_RETRY_DELAYS):
                raise
            log_event(
                logger,
                "recording_start_mic_retry",
                {"attempt": attempt, "error": repr(exc)},
                level=logging.WARNING,
            )
            # -9986 is usually a stale PortAudio device snapshot (BT
            # headset reconnected/switched profile), which no amount of
            # plain retrying fixes — rescan before the next attempt.
            # Safe here: the failed start left no PortAudio stream open.
            try:
                MicStream.reinitialize_portaudio()
                log_event(logger, "recording_start_portaudio_reinit", {})
            except Exception as reinit_exc:
                log_event(
                    logger,
                    "recording_start_portaudio_reinit_failed",
                    {"error": repr(reinit_exc)},
                    level=logging.WARNING,
                )


@router.post(
    "/recording/start",
    response_model=StartRecordingResponse,
    status_code=status.HTTP_200_OK,
)
def start_recording(
    payload: StartRecordingRequest, request: Request
) -> StartRecordingResponse:
    # def (not async): recorder.start() is sync + can take hundreds of
    # ms (HAL STEP1-3). FastAPI runs def-endpoints in the threadpool —
    # event loop is not blocked. set_recording_active is a plain bool
    # setter (queue_manager.py:226-228), safe from any thread.
    recorder = _get_recorder(request)
    manager = _get_manager(request)

    mode = RecordingMode(payload.mode)
    try:
        output_path = _output_path_for(mode)
    except _RecordingsDirUnavailable as exc:
        # Resolved BEFORE set_recording_active so 503 doesn't briefly
        # raise/clear the queue-pause flag for a request that never
        # touched HAL.
        log_event(
            logger,
            "recording_start_recordings_dir_unavailable",
            {"path": exc.path, "message": exc.message},
            level=logging.WARNING,
        )
        raise HTTPException(
            status_code=503,
            detail={
                "error": "recordings_dir_unavailable",
                "path": exc.path,
                "message": exc.message,
            },
        ) from exc

    # The flag means "is recording in progress?", not "did this request
    # succeed?". We may ONLY clear it when WE were the ones who put it
    # up AND our own attempt rolled back to idle. Any other failure
    # (recorder_not_idle = a different recording is live) must leave
    # the flag untouched, otherwise we'd unpause the queue worker
    # mid-recording and start ASR competing for CPU with the live tap.
    flag_owner = False
    try:
        manager.set_recording_active(True)
        flag_owner = True
        _start_with_recovery(recorder, output_path, mode)
    # ORDER MATTERS: subclasses first, bare RuntimeError last.
    # ScreenRecordingPermissionError IS-A TapError IS-A RuntimeError;
    # AggregateCaptureError IS-A RuntimeError. A bare `except
    # RuntimeError` at the top would swallow 403/503 cases and leak
    # them as 500. Keep this ladder ordered narrow → wide.
    except ScreenRecordingPermissionError as exc:
        if flag_owner:
            manager.set_recording_active(False)
        log_event(
            logger,
            "recording_start_tcc_denied",
            {"raw_status": exc.raw_status, "message": str(exc)},
            level=logging.WARNING,
        )
        raise HTTPException(
            status_code=403,
            detail={
                "error": "screen_recording_permission_denied",
                "raw_status": exc.raw_status,
                "message": str(exc),
            },
        ) from exc
    except TapError as exc:
        if flag_owner:
            manager.set_recording_active(False)
        log_event(
            logger,
            "recording_start_tap_error",
            {"raw_status": exc.raw_status, "message": str(exc)},
            level=logging.ERROR,
        )
        raise HTTPException(
            status_code=503,
            detail={
                "error": "tap_setup_failed",
                "raw_status": exc.raw_status,
                "message": str(exc),
            },
        ) from exc
    except AggregateCaptureError as exc:
        if flag_owner:
            manager.set_recording_active(False)
        log_event(
            logger,
            "recording_start_aggregate_error",
            {"raw_status": exc.raw_status, "message": str(exc)},
            level=logging.ERROR,
        )
        raise HTTPException(
            status_code=503,
            detail={
                "error": "aggregate_capture_failed",
                "raw_status": exc.raw_status,
                "message": str(exc),
            },
        ) from exc
    except RuntimeError as exc:
        msg = str(exc)
        code, body = _runtime_error_payload(exc)
        if msg.startswith("recorder_not_idle"):
            # A LIVE recording elsewhere must keep the queue paused — but
            # only then. recorder_not_idle also fires from states with no
            # recording in flight (a "failed" race with another resetter);
            # leaving the flag up there would pause the ASR queue until a
            # backend restart (the 2026-07-20 stuck-queue incident).
            live = recorder.get_status().state in (
                "setting_up",
                "recording",
                "stopping",
            )
            if not live and flag_owner:
                manager.set_recording_active(False)
            raise HTTPException(status_code=code, detail=body) from exc
        # Real start failure: rollback tore the HAL down and parked the
        # recorder in "failed" (next start auto-resets it). No recording
        # is running — safe to release the flag we set.
        if flag_owner:
            manager.set_recording_active(False)
        raise HTTPException(status_code=code, detail=body) from exc
    except PortAudioError as exc:
        # Mic open failed even after MIC_RETRY_DELAYS retries. Before
        # this rung existed, PortAudioError leaked as an unhandled 500
        # AND skipped the flag cleanup — the second half of the
        # stuck-queue incident.
        if flag_owner:
            manager.set_recording_active(False)
        log_event(
            logger,
            "recording_start_mic_open_failed",
            {"error": repr(exc)},
            level=logging.ERROR,
        )
        raise HTTPException(
            status_code=503,
            detail={
                "error": "mic_open_failed",
                "message": (
                    "Не удалось открыть микрофон. Такое бывает в момент "
                    "подключения Bluetooth-наушников — попробуйте ещё раз "
                    "через несколько секунд."
                ),
            },
        ) from exc

    s = recorder.get_status()
    # Invariant after successful start(): state == "recording",
    # recording_id and started_at are non-None.
    assert s.recording_id is not None
    assert s.started_at is not None
    return StartRecordingResponse(
        recording_id=s.recording_id,
        mode=payload.mode,
        file_path=str(output_path),
        started_at=s.started_at,
    )


@router.post(
    "/recording/stop",
    response_model=StopRecordingResponse,
    status_code=status.HTTP_200_OK,
)
async def stop_recording(request: Request) -> StopRecordingResponse:
    # async def: we await manager.submit() below. recorder.stop() is
    # sync + slow (consumer.join up to 2s, writer.close on disk) —
    # wrap explicitly in to_thread so the event loop stays responsive.
    recorder = _get_recorder(request)
    manager = _get_manager(request)

    # Pre-stop guards (recorder_not_recording / already_stopping) raise
    # BEFORE any state mutation in recorder.stop() (recorder.py:189-204).
    # In those cases the flag was never ours to clear in this request;
    # the lifecycle owner is whichever start() set it. Do not touch
    # the flag on those paths.
    try:
        result = await asyncio.to_thread(recorder.stop)
    except RuntimeError as exc:
        code, body = _runtime_error_payload(exc)
        raise HTTPException(status_code=code, detail=body) from exc

    # try/finally guarantees the flag drops even if submit() raises.
    # By this point recorder is back at "idle" (recorder.py:462-463,
    # 739-740 — _reset_runtime_to_idle_locked runs in stop's finally).
    try:
        job = await manager.submit(
            result.file_path,
            language="ru",
            preset="balanced",
            recording_mode=result.mode.value,
        )
        # Recording-originated jobs skip the ConfirmationCard: auto-confirm
        # with diarization ON and auto speaker count (n_speakers_hint=None →
        # distance-threshold clustering). Uploaded files still go through
        # the card. user_was_not_alone_in_room stays False — enabling it
        # requires an explicit user statement (CLAUDE.md rule), which the
        # auto path cannot provide.
        confirmed, skipped = await manager.confirm_jobs(
            [job.id],
            diarization_enabled=True,
            n_speakers_hint=None,
            user_was_not_alone_in_room=False,
        )
        if skipped:
            # Job stays awaiting_confirmation; the card is the fallback.
            log_event(
                logger,
                "recording_auto_confirm_skipped",
                {"job_id": job.id, "skipped": skipped},
            )
    finally:
        manager.set_recording_active(False)

    return StopRecordingResponse(
        recording_id=result.recording_id,
        file_path=str(result.file_path),
        mode=result.mode.value,
        channels=result.channels,
        sample_rate=result.sample_rate,
        duration_seconds=result.duration_seconds,
        job_id=job.id,
        job_state=job.state,
    )


@router.get("/recording/status", response_model=RecordingStatusResponse)
def get_recording_status(request: Request) -> RecordingStatusResponse:
    # def: get_status() is microseconds under RLock (recorder.py:94-105).
    # No I/O. FastAPI runs in threadpool — fine.
    recorder = _get_recorder(request)
    return _status_response(recorder.get_status())
