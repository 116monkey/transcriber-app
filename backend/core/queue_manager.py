from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from ..asr import mock_engine, model_policy
from ..asr.diarization import DiarizationError, DiarizationProcessor
from ..asr.ffmpeg_pipeline import FfmpegError, FfmpegPreprocessor, PreprocessedAudio
from ..asr.mlx_engine import (
    MlxTranscribeError,
    MlxTranscriber,
    ModelNotInCacheError,
    TranscribedSegment,
)
from ..asr.speaker_assignment import (
    AssignmentResult,
    ProcessingContext,
    SpeakerAssignmentError,
    SpeakerAssignmentProcessor,
)
from ..asr.transcript_schema import (
    DiarizationOff,
    DiarizationOn,
    ProcessingMetadata,
    SourceMedia,
    TranscriptDocument,
    save_transcript,
)
from ..asr.vad import SpeechSegment, VADError, VADProcessor
from . import storage
from .logging_setup import get_logger, log_event

JobState = Literal[
    "created",
    "awaiting_confirmation",
    "queued",
    "preprocessing",
    "transcribing",
    "diarization",
    "post_processing",
    "exporting",
    "completed",
    "failed",
]

FailureReason = Literal[
    "ffmpeg",
    "model_load",
    "vad",
    "transcribe",
    "diarization",
    "post_processing",
    "merge",            # deprecated: pre-Phase-4 this was post_processing.
                        # New post_processing failures get reason
                        # "post_processing". "merge" is kept only for
                        # backward compatibility with persisted failed-jobs
                        # from Phase 3.
    "export",
    "internal",
    "interrupted_restart",
]

_ACTIVE_STATES: frozenset[str] = frozenset(
    {"preprocessing", "transcribing", "diarization", "post_processing", "exporting"}
)
# awaiting_confirmation is intentionally absent: it's passive waiting for
# user input, no compute has started, and it must survive a backend
# restart so the user sees the same confirmation card after restart.
_INCOMPLETE_ON_RESTART: frozenset[str] = frozenset(
    {
        "created",
        "queued",
        "preprocessing",
        "transcribing",
        "diarization",
        "post_processing",
        "exporting",
    }
)

_STAGE_TO_FAILURE: dict[str, FailureReason] = {
    "preprocessing": "ffmpeg",
    "transcribing": "transcribe",
    "diarization": "diarization",
    "post_processing": "post_processing",
    "exporting": "export",
}

_VIDEO_EXTENSIONS: frozenset[str] = frozenset({".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"})


def _media_type_for(path: Path) -> str:
    return "video" if path.suffix.lower() in _VIDEO_EXTENSIONS else "audio"


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass
class Job:
    id: str
    file_path: str
    original_filename: str
    language: str
    preset: str
    state: JobState
    failure_reason: FailureReason | None
    created_at: str
    updated_at: str
    transcript_path: str | None = None
    error_message: str | None = None
    # v4 fields — populated by submit/confirm flow in #8 and consumed by
    # the new _run_job pipeline in #9. Defaults make every previously
    # persisted Phase 3 job loadable without migration.
    detected_scenario: Literal["online", "in_person", "uploaded_mono", "uploaded_stereo"] | None = None
    recording_mode: Literal["online_meeting", "in_person_meeting"] | None = None
    diarization_enabled: bool = False
    n_speakers_hint: int | None = None
    user_was_not_alone_in_room: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Job":
        return cls(
            id=data["id"],
            file_path=data["file_path"],
            original_filename=data["original_filename"],
            language=data["language"],
            preset=data["preset"],
            state=data["state"],
            failure_reason=data.get("failure_reason"),
            created_at=data["created_at"],
            updated_at=data["updated_at"],
            transcript_path=data.get("transcript_path"),
            error_message=data.get("error_message"),
            detected_scenario=data.get("detected_scenario"),
            recording_mode=data.get("recording_mode"),
            diarization_enabled=data.get("diarization_enabled", False),
            n_speakers_hint=data.get("n_speakers_hint"),
            user_was_not_alone_in_room=data.get("user_was_not_alone_in_room", False),
        )


@dataclass
class _StageError(Exception):
    stage: str
    message: str

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"{self.stage}: {self.message}"


@dataclass
class _Snapshot:
    jobs: dict[str, Job] = field(default_factory=dict)


class QueueManager:
    def __init__(
        self,
        *,
        ffmpeg_path: str | None = None,
        use_mock_engine: bool = False,
    ) -> None:
        self._jobs: dict[str, Job] = {}
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._worker_task: asyncio.Task | None = None
        self._active_transcribe_lock = asyncio.Lock()
        self._active_preprocess_lock = asyncio.Lock()
        self._recording_active = False
        self._stop_event = asyncio.Event()
        self._state_lock = asyncio.Lock()
        self._logger = get_logger("queue")
        self._state_path = storage.get_jobs_state_path()
        self._ffmpeg_path = ffmpeg_path
        self._use_mock_engine = use_mock_engine
        self._vad = VADProcessor() if not use_mock_engine else None
        if not use_mock_engine and ffmpeg_path:
            self._ffmpeg = FfmpegPreprocessor(
                ffmpeg_path=ffmpeg_path,
                work_dir=storage.get_preprocessed_dir(),
            )
            self._mlx = MlxTranscriber(ffmpeg_path=ffmpeg_path)
        else:
            self._ffmpeg = None
            self._mlx = None
        # Eager but free: DiarizationProcessor only allocates None +
        # Lock, the Resemblyzer encoder loads inside diarize() on first
        # call (and is cached across jobs). SpeakerAssignmentProcessor
        # is pure arithmetic. In mock mode neither is invoked.
        self._diarization = DiarizationProcessor()
        self._assignment = SpeakerAssignmentProcessor()

    async def start(self) -> None:
        if self._worker_task is not None:
            return
        self._restore_state()
        for job in self._jobs.values():
            if job.state == "queued":
                self._queue.put_nowait(job.id)
        self._worker_task = asyncio.create_task(self._worker_loop(), name="queue-worker")
        log_event(self._logger, "queue_worker_started", {"jobs": len(self._jobs)})

    async def stop(self) -> None:
        self._stop_event.set()
        if self._worker_task is not None:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except (asyncio.CancelledError, Exception):
                pass
            self._worker_task = None
        log_event(self._logger, "queue_worker_stopped", {})

    def set_recording_active(self, active: bool) -> None:
        self._recording_active = active
        log_event(self._logger, "recording_active_flag", {"active": active})

    async def submit(
        self,
        file_path: Path,
        language: str,
        preset: str,
        *,
        recording_mode: Literal["online_meeting", "in_person_meeting"] | None = None,
    ) -> Job:
        # Detect scenario BEFORE creating the Job. If probe fails on a
        # broken upload, we propagate FfmpegError and create no job at
        # all — cleanup of the inputs/ copy is the API layer's job (#10).
        detected_scenario = await self._detect_scenario(file_path, recording_mode)

        job_id = str(uuid.uuid4())
        now = _utcnow_iso()
        job = Job(
            id=job_id,
            file_path=str(file_path),
            original_filename=file_path.name,
            language=language,
            preset=preset,
            state="created",
            failure_reason=None,
            created_at=now,
            updated_at=now,
            detected_scenario=detected_scenario,
            recording_mode=recording_mode,
        )
        self._jobs[job_id] = job
        log_event(
            self._logger,
            "job_created",
            {
                "job_id": job_id,
                "file": job.original_filename,
                "preset": preset,
                "language": language,
                "detected_scenario": detected_scenario,
                "recording_mode": recording_mode,
            },
        )
        # v4: job waits for user confirmation (diarization on/off, hint,
        # was_not_alone). It does NOT enter the work queue here — that
        # happens in confirm_jobs(). cancel_awaiting() is the way out.
        await self._transition(job, "awaiting_confirmation")
        return job

    async def _detect_scenario(
        self,
        file_path: Path,
        recording_mode: Literal["online_meeting", "in_person_meeting"] | None,
    ) -> Literal["online", "in_person", "uploaded_mono", "uploaded_stereo"]:
        if recording_mode == "online_meeting":
            return "online"
        if recording_mode == "in_person_meeting":
            return "in_person"
        # Uploaded path — probe channel count via ffmpeg/ffprobe.
        # >=2 channels are treated as stereo regardless of layout;
        # 5.1 uploads (rare) will use channels 0/1 in ffmpeg_pipeline.
        channels = await asyncio.to_thread(self._probe_channels, file_path)
        return "uploaded_mono" if channels <= 1 else "uploaded_stereo"

    def _probe_channels(self, file_path: Path) -> int:
        if self._ffmpeg is None:
            # Mock mode has no ffmpeg binary to probe with. Default to
            # mono — tests that need a specific scenario pass
            # recording_mode explicitly.
            return 1
        return self._ffmpeg.probe_channels(file_path)

    async def confirm_jobs(
        self,
        job_ids: list[str],
        *,
        diarization_enabled: bool,
        n_speakers_hint: int | None,
        user_was_not_alone_in_room: bool,
    ) -> tuple[list[str], list[dict]]:
        """Bulk-confirm awaiting jobs and put them on the work queue.

        Returns (confirmed_ids, skipped) where skipped items look like
        {"job_id": str, "reason": "not_found" | "not_awaiting_confirmation",
         "current_state": JobState | None}.

        user_was_not_alone_in_room is silently coerced to False for any
        job whose detected_scenario isn't stereo (online / uploaded_stereo);
        an INFO log "user_was_not_alone_in_room_ignored" is emitted per
        affected job so the discrepancy is visible in diagnostics.
        """
        confirmed: list[str] = []
        skipped: list[dict] = []
        async with self._state_lock:
            for jid in job_ids:
                job = self._jobs.get(jid)
                if job is None:
                    skipped.append(
                        {"job_id": jid, "reason": "not_found", "current_state": None}
                    )
                    continue
                if job.state != "awaiting_confirmation":
                    skipped.append(
                        {
                            "job_id": jid,
                            "reason": "not_awaiting_confirmation",
                            "current_state": job.state,
                        }
                    )
                    continue

                is_stereo_scenario = job.detected_scenario in (
                    "online",
                    "uploaded_stereo",
                )
                effective_was_not_alone = (
                    user_was_not_alone_in_room and is_stereo_scenario
                )
                if user_was_not_alone_in_room and not effective_was_not_alone:
                    log_event(
                        self._logger,
                        "user_was_not_alone_in_room_ignored",
                        {
                            "job_id": jid,
                            "detected_scenario": job.detected_scenario,
                        },
                    )

                job.diarization_enabled = diarization_enabled
                job.n_speakers_hint = n_speakers_hint
                job.user_was_not_alone_in_room = effective_was_not_alone

                await self._transition(job, "queued")
                self._queue.put_nowait(jid)
                confirmed.append(jid)

        log_event(
            self._logger,
            "jobs_confirmed",
            {
                "n_confirmed": len(confirmed),
                "n_skipped": len(skipped),
                "diarization_enabled": diarization_enabled,
                "n_speakers_hint": n_speakers_hint,
                "user_was_not_alone_in_room": user_was_not_alone_in_room,
            },
        )
        return confirmed, skipped

    async def cancel_awaiting(
        self, job_id: str, *, delete_source: bool = False
    ) -> Literal["ok", "not_found", "wrong_state"]:
        """Remove a job that's still awaiting user confirmation.

        Also deletes the copy under inputs/ when the job's file_path
        lives there. Files outside inputs/ are left alone (defensive —
        a stray Phase 3 job might reference an original location).

        When delete_source=True, additionally removes the file when it
        lives under recordings/. Both sides of the containment check
        are .resolve()d — so a recording symlinked outside is NOT
        removed, and macOS /var → /private/var doesn't trip the guard.

        Returns a string outcome (no raise) so the API layer can map
        cleanly to HTTP codes.
        """
        async with self._state_lock:
            job = self._jobs.get(job_id)
            if job is None:
                return "not_found"
            if job.state != "awaiting_confirmation":
                return "wrong_state"

            inputs_dir = storage.get_inputs_dir().resolve()
            file_path = Path(job.file_path).resolve()
            try:
                file_is_in_inputs = file_path.is_relative_to(inputs_dir)
            except (OSError, ValueError):
                file_is_in_inputs = False
            if file_is_in_inputs:
                file_path.unlink(missing_ok=True)

            if delete_source:
                recordings_dir = storage.get_recordings_dir().resolve()
                try:
                    file_is_in_recordings = file_path.is_relative_to(recordings_dir)
                except (OSError, ValueError):
                    file_is_in_recordings = False
                if file_is_in_recordings:
                    file_path.unlink(missing_ok=True)

            del self._jobs[job_id]
            await asyncio.to_thread(self._persist_state)
            log_event(
                self._logger,
                "job_cancelled",
                {
                    "job_id": job_id,
                    "detected_scenario": job.detected_scenario,
                    "delete_source": delete_source,
                },
            )
            return "ok"

    def list_jobs(self) -> list[Job]:
        return sorted(self._jobs.values(), key=lambda j: j.created_at)

    def get_job(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def delete_job(self, job_id: str) -> Literal["ok", "not_found", "active"]:
        job = self._jobs.get(job_id)
        if job is None:
            return "not_found"
        if job.state in _ACTIVE_STATES:
            return "active"
        if job.transcript_path:
            transcript_file = storage.get_app_dir() / job.transcript_path
            try:
                transcript_file.unlink()
            except FileNotFoundError:
                pass
        del self._jobs[job_id]
        self._persist_state()
        log_event(self._logger, "job_deleted", {"job_id": job_id})
        return "ok"

    async def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                job_id = await self._queue.get()
            except asyncio.CancelledError:
                break
            if self._recording_active:
                self._queue.put_nowait(job_id)
                try:
                    await asyncio.sleep(0.5)
                except asyncio.CancelledError:
                    break
                continue
            job = self._jobs.get(job_id)
            if job is None or job.state != "queued":
                continue
            try:
                await self._run_job(job)
            except asyncio.CancelledError:
                break
            except Exception as exc:  # noqa: BLE001 - last-resort guard
                await self._fail(job, "internal", str(exc))

    async def _run_job(self, job: Job) -> None:
        if self._use_mock_engine:
            await self._run_job_mock(job)
            return

        model_id = model_policy.model_id_for(model_policy.Preset(job.preset))
        if not model_policy.is_model_in_cache(model_id):
            await self._fail(
                job,
                "model_load",
                f"model_not_in_cache: {model_id}. Run POST /models/install with the preset first.",
            )
            return
        if self._ffmpeg is None or self._mlx is None:
            await self._fail(job, "internal", "queue_manager_not_initialized_with_ffmpeg")
            return

        is_stereo = job.detected_scenario in ("online", "uploaded_stereo")
        started_at = time.monotonic()
        diarization_seconds = 0.0
        stage = "preprocessing"
        try:
            async with self._active_preprocess_lock:
                await self._transition(job, "preprocessing")
                preprocessed: PreprocessedAudio = await asyncio.to_thread(
                    self._ffmpeg.preprocess, Path(job.file_path), job.id
                )

            stage = "transcribing"
            l_speech = r_speech = m_speech = None
            l_segs = r_segs = m_segs = None
            async with self._active_transcribe_lock:
                await self._transition(job, "transcribing")
                if is_stereo:
                    l_speech, l_segs = await self._transcribe_one(
                        preprocessed.left_path,
                        language=job.language,
                        model_id=model_id,
                        job_id=job.id,
                    )
                    r_speech, r_segs = await self._transcribe_one(
                        preprocessed.right_path,
                        language=job.language,
                        model_id=model_id,
                        job_id=job.id,
                    )
                else:
                    m_speech, m_segs = await self._transcribe_one(
                        preprocessed.left_path,
                        language=job.language,
                        model_id=model_id,
                        job_id=job.id,
                    )

            l_speakers = r_speakers = m_speakers = None
            if job.diarization_enabled:
                stage = "diarization"
                await self._transition(job, "diarization")
                diar_started = time.monotonic()
                if is_stereo:
                    # R is always diarised when enabled; L is diarised
                    # only when the user opted in via was_not_alone.
                    r_speakers = await asyncio.to_thread(
                        self._diarization.diarize,
                        preprocessed.right_path,
                        r_speech,
                        self._hint_for_r(job),
                        job_id=job.id,
                    )
                    if job.user_was_not_alone_in_room:
                        l_speakers = await asyncio.to_thread(
                            self._diarization.diarize,
                            preprocessed.left_path,
                            l_speech,
                            None,  # auto on L per v4 hint distribution
                            job_id=job.id,
                        )
                else:
                    m_speakers = await asyncio.to_thread(
                        self._diarization.diarize,
                        preprocessed.left_path,
                        m_speech,
                        job.n_speakers_hint,
                        job_id=job.id,
                    )
                diarization_seconds = time.monotonic() - diar_started

            stage = "post_processing"
            await self._transition(job, "post_processing")
            ctx = ProcessingContext(
                scenario=job.detected_scenario,  # type: ignore[arg-type]
                diarization_enabled=job.diarization_enabled,
                n_speakers_hint=job.n_speakers_hint,
                user_was_not_alone_in_room=job.user_was_not_alone_in_room,
                left_audio_path=preprocessed.left_path if is_stereo else None,
                right_audio_path=preprocessed.right_path if is_stereo else None,
                mono_audio_path=preprocessed.left_path if not is_stereo else None,
                left_segments=l_segs,
                right_segments=r_segs,
                mono_segments=m_segs,
                left_speakers=l_speakers,
                right_speakers=r_speakers,
                mono_speakers=m_speakers,
            )
            assignment = await asyncio.to_thread(
                self._assignment.process, ctx, job_id=job.id
            )

            stage = "exporting"
            await self._transition(job, "exporting")
            transcript = self._build_transcript(
                job=job,
                preprocessed=preprocessed,
                assignment=assignment,
                model_id=model_id,
                processing_time_seconds=time.monotonic() - started_at,
                diarization_seconds=diarization_seconds,
            )
            transcript_path = storage.get_transcripts_dir() / f"{job.id}.json"
            await asyncio.to_thread(save_transcript, transcript, transcript_path)
            job.transcript_path = str(transcript_path.relative_to(storage.get_app_dir()))

            await self._transition(job, "completed")
        except FfmpegError as exc:
            await self._fail(job, "ffmpeg", str(exc))
        except ModelNotInCacheError as exc:
            await self._fail(job, "model_load", str(exc))
        except VADError as exc:
            await self._fail(job, "vad", str(exc))
        except MlxTranscribeError as exc:
            await self._fail(job, "transcribe", str(exc))
        except DiarizationError as exc:
            await self._fail(job, "diarization", str(exc))
        except SpeakerAssignmentError as exc:
            await self._fail(job, "post_processing", str(exc))
        except Exception as exc:  # noqa: BLE001 - mapped to failure reason
            reason = _STAGE_TO_FAILURE.get(stage, "internal")
            await self._fail(job, reason, str(exc))

    async def _transcribe_one(
        self,
        audio_path: Path,
        *,
        language: str,
        model_id: str,
        job_id: str,
    ) -> tuple[list[SpeechSegment], list[TranscribedSegment]]:
        speech = await asyncio.to_thread(
            self._vad.detect_speech, audio_path, job_id=job_id
        )
        transcribed = await self._mlx.transcribe(
            audio_path,
            language=language,
            model_id=model_id,
            speech_segments=speech,
            job_id=job_id,
        )
        return speech, transcribed

    def _hint_for_r(self, job: Job) -> int | None:
        """v4 hint distribution for stereo+diarization.

        - was_not_alone=False: only R is diarised, hint applies directly
          (user said "N people" -> N remote speakers).
        - was_not_alone=True with hint=N: L gets None (auto), R gets
          max(1, N-1) (heuristic: 1+ local in the room, rest remote).
        - was_not_alone=True with hint=None: both get None.
        """
        if job.user_was_not_alone_in_room and job.n_speakers_hint is not None:
            return max(1, job.n_speakers_hint - 1)
        return job.n_speakers_hint

    async def _run_job_mock(self, job: Job) -> None:
        # NOTE: mock path does NOT run diarization or speaker_assignment
        # stages. The TranscriptDocument from mock_engine carries
        # processing.diarization=None (schema default), which v4 readers
        # interpret as "diarization was not run". This is intentional —
        # mock is a state-machine harness, not a fake diarizer. Tests
        # that need diarised output use the real path with monkey-patched
        # transcriber. See mock_engine.py module docstring.
        stage = "preprocessing"
        try:
            async with self._active_preprocess_lock:
                await self._transition(job, "preprocessing")
                await asyncio.sleep(0.5)

            stage = "transcribing"
            async with self._active_transcribe_lock:
                await self._transition(job, "transcribing")
                transcript = await mock_engine.transcribe(
                    Path(job.file_path),
                    job_id=job.id,
                    language=job.language,
                    preset=job.preset,  # type: ignore[arg-type]
                )

            stage = "post_processing"
            await self._transition(job, "post_processing")
            await asyncio.sleep(0.5)

            stage = "exporting"
            await self._transition(job, "exporting")
            transcript_path = storage.get_transcripts_dir() / f"{job.id}.json"
            await asyncio.to_thread(save_transcript, transcript, transcript_path)
            job.transcript_path = str(transcript_path.relative_to(storage.get_app_dir()))

            await self._transition(job, "completed")
        except Exception as exc:  # noqa: BLE001
            reason = _STAGE_TO_FAILURE.get(stage, "internal")
            await self._fail(job, reason, str(exc))

    def _build_transcript(
        self,
        *,
        job: Job,
        preprocessed: PreprocessedAudio,
        assignment: AssignmentResult,
        model_id: str,
        processing_time_seconds: float,
        diarization_seconds: float,
    ) -> TranscriptDocument:
        if job.diarization_enabled:
            diarization_meta: DiarizationOn | DiarizationOff = DiarizationOn(
                n_speakers_hint=job.n_speakers_hint,
                user_was_not_alone_in_room=job.user_was_not_alone_in_room,
                processing_time_seconds=round(diarization_seconds, 3),
            )
        else:
            diarization_meta = DiarizationOff()

        full_text = " ".join(s.text for s in assignment.segments)
        return TranscriptDocument(
            job_id=job.id,
            source_media=SourceMedia(
                original_filename=job.original_filename,
                media_type=_media_type_for(Path(job.file_path)),  # type: ignore[arg-type]
                duration_seconds=preprocessed.duration_seconds,
                sha256=None,
                is_dual_channel_recording=preprocessed.channels == 2,
            ),
            speaker_display_names={},
            processing=ProcessingMetadata(
                engine="mlx-whisper",
                model_preset=job.preset,  # type: ignore[arg-type]
                model_name=model_id,
                device="apple-silicon",
                language=job.language,
                vad="silero-vad",
                leakage_filter_applied=assignment.leakage_filter_applied,
                processing_time_seconds=round(processing_time_seconds, 3),
                diarization=diarization_meta,
            ),
            segments=assignment.segments,
            full_text=full_text,
        )

    async def _transition(self, job: Job, new_state: JobState) -> None:
        previous = job.state
        job.state = new_state
        job.updated_at = _utcnow_iso()
        log_event(
            self._logger,
            "job_state_change",
            {"job_id": job.id, "from": previous, "to": new_state},
        )
        await asyncio.to_thread(self._persist_state)

    async def _fail(self, job: Job, reason: FailureReason, message: str) -> None:
        previous = job.state
        job.state = "failed"
        job.failure_reason = reason
        job.error_message = message
        job.updated_at = _utcnow_iso()
        log_event(
            self._logger,
            "job_state_change",
            {"job_id": job.id, "from": previous, "to": "failed", "failure_reason": reason, "error": message},
        )
        await asyncio.to_thread(self._persist_state)

    def _persist_state(self) -> None:
        payload = {
            "version": 1,
            "jobs": [j.to_dict() for j in self._jobs.values()],
        }
        path = self._state_path
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                pass
            raise

    def _restore_state(self) -> None:
        path = self._state_path
        if not path.exists():
            return
        try:
            with path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            raw_jobs = data.get("jobs", [])
            restored: dict[str, Job] = {}
            for item in raw_jobs:
                job = Job.from_dict(item)
                if job.state in _INCOMPLETE_ON_RESTART:
                    job.state = "failed"
                    job.failure_reason = "interrupted_restart"
                    job.error_message = "Job was interrupted by backend restart"
                    job.updated_at = _utcnow_iso()
                restored[job.id] = job
            self._jobs = restored
            log_event(
                self._logger,
                "queue_state_restored",
                {"jobs": len(restored)},
            )
            self._persist_state()
        except (json.JSONDecodeError, OSError, KeyError) as exc:
            backup = path.with_name(
                f"{path.stem}.broken-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}{path.suffix}"
            )
            try:
                path.rename(backup)
            except OSError:
                pass
            log_event(
                self._logger,
                "queue_state_restore_failed",
                {"error": str(exc), "backup": str(backup)},
            )
            self._jobs = {}
