"""HTTP-contract smoke for backend/api/recording.py — no live HAL,
no new deps (raw ASGI calls into the FastAPI app, no httpx/TestClient).

Validates the REST surface in isolation by injecting fake Recorder and
fake QueueManager into app.state and asserting:

  1. GET /recording/status in idle → 200, schema exactly mirrors
     RecorderStatus fields from backend/capture/base.py.
  2. Double POST /recording/start → first 200, second 409 with
     {error: recorder_not_idle, state: "recording"}; recording_active
     flag is NOT cleared by the failed second request (load-bearing —
     the live recording must keep the ASR worker paused).
  3. POST /recording/stop in idle → 409 with
     {error: recorder_not_recording}; flag NOT touched.
  4. POST /recording/start under missing TCC →
     ScreenRecordingPermissionError → 403 with raw_status; flag
     restored to False (our attempt rolled back).
  5. POST /recording/start under TapError → 503 with raw_status; flag
     restored to False. This pairs with (4) to prove the except-ladder
     orders ScreenRecordingPermissionError BEFORE TapError — without
     both 403 and 503 the order can't be falsified.
  6. POST /recording/start under AggregateCaptureError → 503.
  7. POST /recording/stop happy-path → 200, response contains job_id
     and job_state="queued" (backend auto-confirms recording jobs with
     diarization ON + auto speaker count); flag transitions True →
     False around submit(); filename uses online- prefix.
  8. in_person_meeting → filename uses in-person- prefix, channels=1.
  9. Recorder parked in "failed" → next start auto-resets it and
     succeeds (recording.py:_start_with_recovery + recorder.reset_failed).
 10. Transient PortAudioError on mic open → retried per MIC_RETRY_DELAYS
     and succeeds.
 11. Persistent PortAudioError → 503 {error: mic_open_failed}, flag
     released (was leaking as unhandled 500 + stuck flag).
 12. recorder_not_idle 409 with NO live recording (stale-state race) →
     flag released; queue must not stay paused (2026-07-20 incident).

Exit codes:
    0 — all green.
    1 — any assertion failure.
"""
from __future__ import annotations

import asyncio
import json
import sys
import threading
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI  # noqa: E402
from sounddevice import PortAudioError  # noqa: E402

import backend.api.recording as recording_api  # noqa: E402
from backend.api.recording import router as recording_router  # noqa: E402

# Retry delays are real seconds in prod; zero them so smoke runs instantly.
recording_api.MIC_RETRY_DELAYS = (0.0, 0.0)
from backend.capture.base import (  # noqa: E402
    RecorderStatus,
    RecordingMode,
    RecordingResult,
)
from backend.capture.coreaudio_ioproc import AggregateCaptureError  # noqa: E402
from backend.capture.tap_manager import (  # noqa: E402
    ScreenRecordingPermissionError,
    TapError,
)


# ---- minimal ASGI client (no httpx) ---------------------------------


@dataclass
class _Resp:
    status: int
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8")) if self.body else None

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


async def _asgi_call(
    app: FastAPI, method: str, path: str, body: dict | None = None
) -> _Resp:
    raw = json.dumps(body).encode("utf-8") if body is not None else b""
    headers: list[tuple[bytes, bytes]] = []
    if body is not None:
        headers.append((b"content-type", b"application/json"))
        headers.append((b"content-length", str(len(raw)).encode()))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "server": ("testserver", 80),
        "client": ("testclient", 12345),
        "app": app,
    }

    request_sent = False

    async def receive() -> dict:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": raw, "more_body": False}
        return {"type": "http.disconnect"}

    status_holder: list[int] = []
    body_chunks: list[bytes] = []

    async def send(message: dict) -> None:
        if message["type"] == "http.response.start":
            status_holder.append(message["status"])
        elif message["type"] == "http.response.body":
            body_chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    return _Resp(status=status_holder[0], body=b"".join(body_chunks))


def _call(app: FastAPI, method: str, path: str, body: dict | None = None) -> _Resp:
    return asyncio.run(_asgi_call(app, method, path, body))


# ---- fakes ----------------------------------------------------------


class FakeRecorder:
    """Minimal Recorder stand-in. Drives start/stop through scripted
    behaviour per test case. Mirrors the real-Recorder invariant that
    start() only mutates state on success; on raise, state stays idle.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._state: str = "idle"
        self._recording_id: str | None = None
        self._mode: RecordingMode | None = None
        self._started_at: str | None = None
        self._file_path: str | None = None
        self._error: str | None = None
        self.start_raises: BaseException | None = None
        self.start_always_raises: BaseException | None = None
        self.stop_raises: BaseException | None = None
        self.stop_returns: RecordingResult | None = None
        self.start_calls: int = 0
        self.stop_calls: int = 0

    def get_status(self) -> RecorderStatus:
        with self._lock:
            return RecorderStatus(
                state=self._state,  # type: ignore[arg-type]
                recording_id=self._recording_id,
                mode=self._mode,
                started_at=self._started_at,
                duration_seconds=0.0,
                sample_count=0,
                file_path=self._file_path,
                error=self._error,
            )

    def reset_failed(self) -> bool:
        # Mirrors the real Recorder.reset_failed contract: only a "failed"
        # recorder resets; anything else is a no-op returning False.
        with self._lock:
            if self._state != "failed":
                return False
            self._state = "idle"
            self._error = None
            return True

    def start(self, output_path: Path, mode: RecordingMode) -> None:
        with self._lock:
            self.start_calls += 1
            if self._state != "idle":
                raise RuntimeError(f"recorder_not_idle: state={self._state}")
            if self.start_always_raises is not None:
                # Mirrors the real recorder: a failed start parks in "failed".
                self._state = "failed"
                self._error = repr(self.start_always_raises)
                raise self.start_always_raises
            if self.start_raises is not None:
                exc = self.start_raises
                self.start_raises = None  # one-shot
                if isinstance(exc, PortAudioError):
                    self._state = "failed"
                    self._error = repr(exc)
                raise exc
            self._state = "recording"
            self._recording_id = f"fake-{self.start_calls}"
            self._mode = mode
            self._started_at = "2026-06-07T00:00:00.000+00:00"
            self._file_path = str(output_path)

    def stop(self) -> RecordingResult:
        with self._lock:
            self.stop_calls += 1
            if self._state != "recording":
                raise RuntimeError(f"recorder_not_recording: state={self._state}")
            if self.stop_raises is not None:
                exc = self.stop_raises
                self.stop_raises = None
                raise exc
            assert self._file_path is not None
            assert self._mode is not None
            result = self.stop_returns or RecordingResult(
                recording_id=self._recording_id or "fake",
                file_path=Path(self._file_path),
                mode=self._mode,
                channels=2 if self._mode == RecordingMode.ONLINE_MEETING else 1,
                sample_rate=48000,
                duration_seconds=1.23,
            )
            self._state = "idle"
            self._recording_id = None
            self._mode = None
            self._started_at = None
            self._file_path = None
            return result


@dataclass
class FakeJob:
    id: str
    state: str = "awaiting_confirmation"


@dataclass
class FakeQueueManager:
    recording_active: bool = False
    submit_calls: list[dict] = field(default_factory=list)
    confirm_calls: list[dict] = field(default_factory=list)
    flag_history: list[bool] = field(default_factory=list)
    jobs: dict[str, FakeJob] = field(default_factory=dict)

    def set_recording_active(self, active: bool) -> None:
        self.recording_active = active
        self.flag_history.append(active)

    async def submit(
        self,
        file_path: Path,
        language: str,
        preset: str,
        *,
        recording_mode: str | None = None,
    ) -> FakeJob:
        self.submit_calls.append(
            {
                "file_path": str(file_path),
                "language": language,
                "preset": preset,
                "recording_mode": recording_mode,
            }
        )
        job = FakeJob(id=f"job-{len(self.submit_calls)}")
        self.jobs[job.id] = job
        return job

    async def confirm_jobs(
        self,
        job_ids: list[str],
        *,
        diarization_enabled: bool,
        n_speakers_hint: int | None,
        user_was_not_alone_in_room: bool,
    ) -> tuple[list[str], list[dict]]:
        self.confirm_calls.append(
            {
                "job_ids": list(job_ids),
                "diarization_enabled": diarization_enabled,
                "n_speakers_hint": n_speakers_hint,
                "user_was_not_alone_in_room": user_was_not_alone_in_room,
            }
        )
        confirmed: list[str] = []
        skipped: list[dict] = []
        for jid in job_ids:
            job = self.jobs.get(jid)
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
            job.state = "queued"
            confirmed.append(jid)
        return confirmed, skipped


# ---- harness --------------------------------------------------------


def _build_app() -> tuple[FastAPI, FakeRecorder, FakeQueueManager]:
    app = FastAPI()
    app.include_router(recording_router)
    rec = FakeRecorder()
    qm = FakeQueueManager()
    app.state.recorder = rec
    app.state.queue_manager = qm
    return app, rec, qm


class SmokeFail(AssertionError):
    pass


def _check(cond: bool, msg: str) -> None:
    if not cond:
        raise SmokeFail(msg)


# ---- cases ----------------------------------------------------------


def case_status_idle() -> None:
    app, rec, qm = _build_app()
    r = _call(app, "GET", "/recording/status")
    _check(r.status == 200, f"status idle code={r.status}")
    body = r.json()
    expected_keys = {
        "state",
        "recording_id",
        "mode",
        "started_at",
        "duration_seconds",
        "sample_count",
        "file_path",
        "error",
    }
    _check(set(body.keys()) == expected_keys, f"status keys={set(body.keys())}")
    _check(body["state"] == "idle", f"state={body['state']}")
    _check(body["recording_id"] is None, "recording_id should be null")
    _check(body["mode"] is None, "mode should be null")
    _check(body["started_at"] is None, "started_at should be null")
    _check(body["duration_seconds"] == 0.0, f"duration={body['duration_seconds']}")
    _check(body["sample_count"] == 0, f"sample_count={body['sample_count']}")
    _check(body["file_path"] is None, "file_path should be null")
    _check(body["error"] is None, "error should be null")


def case_double_start_returns_409() -> None:
    app, rec, qm = _build_app()
    r1 = _call(app, "POST", "/recording/start", {"mode": "online_meeting"})
    _check(r1.status == 200, f"first start code={r1.status} body={r1.text}")
    _check(qm.recording_active is True, "flag should be True after first start")

    r2 = _call(app, "POST", "/recording/start", {"mode": "online_meeting"})
    _check(r2.status == 409, f"second start code={r2.status} body={r2.text}")
    body = r2.json()["detail"]
    _check(body["error"] == "recorder_not_idle", f"error={body}")
    _check(body["state"] == "recording", f"state={body}")
    # BLOCKER from review: second (failing) start MUST NOT clear the
    # flag — a live recording is in progress, the worker must stay
    # paused. (The endpoint may re-assert True before discovering the
    # conflict; that's a functional no-op since the value is already
    # True. The regression we guard against is `False` appearing in
    # history, not idempotent True re-asserts.)
    _check(
        qm.recording_active is True,
        "recording_active flag was cleared by failing not_idle — REGRESSION",
    )
    _check(
        False not in qm.flag_history,
        f"flag_history contains False during live recording: {qm.flag_history}",
    )

    s = _call(app, "GET", "/recording/status").json()
    _check(s["state"] == "recording", f"status state={s['state']}")
    _check(s["mode"] == "online_meeting", f"status mode={s['mode']}")


def case_stop_in_idle_returns_409() -> None:
    app, rec, qm = _build_app()
    r = _call(app, "POST", "/recording/stop")
    _check(r.status == 409, f"stop in idle code={r.status} body={r.text}")
    body = r.json()["detail"]
    _check(body["error"] == "recorder_not_recording", f"error={body}")
    _check(body["state"] == "idle", f"state={body}")
    _check(qm.flag_history == [], f"flag history non-empty: {qm.flag_history}")


def case_tcc_denied_returns_403() -> None:
    app, rec, qm = _build_app()
    rec.start_raises = ScreenRecordingPermissionError(
        "AudioHardwareCreateProcessTap denied — Screen Recording permission likely missing",
        raw_status=1852797029,
    )
    r = _call(app, "POST", "/recording/start", {"mode": "online_meeting"})
    _check(r.status == 403, f"tcc denied code={r.status} body={r.text}")
    body = r.json()["detail"]
    _check(
        body["error"] == "screen_recording_permission_denied",
        f"error={body}",
    )
    _check(body["raw_status"] == 1852797029, f"raw_status={body}")
    _check(
        qm.recording_active is False,
        f"flag stuck True after failed TCC start: history={qm.flag_history}",
    )
    _check(
        qm.flag_history == [True, False],
        f"flag_history={qm.flag_history} expected [True, False]",
    )


def case_tap_error_returns_503() -> None:
    """Pairs with case_tcc_denied_returns_403 — proves
    ScreenRecordingPermissionError is caught BEFORE TapError (parent
    class). If except-ladder were inverted (TapError first), this case
    would still be 503 BUT the 403 case above would also become 503,
    failing simultaneously. The pair is the load-bearing assertion.
    """
    app, rec, qm = _build_app()
    rec.start_raises = TapError(
        "AudioHardwareCreateAggregateDevice status=560030580",
        raw_status=560030580,
    )
    r = _call(app, "POST", "/recording/start", {"mode": "online_meeting"})
    _check(r.status == 503, f"tap error code={r.status} body={r.text}")
    body = r.json()["detail"]
    _check(body["error"] == "tap_setup_failed", f"error={body}")
    _check(body["raw_status"] == 560030580, f"raw_status={body}")
    _check(
        qm.recording_active is False,
        f"flag stuck True after failed TapError start: history={qm.flag_history}",
    )
    _check(
        qm.flag_history == [True, False],
        f"flag_history={qm.flag_history} expected [True, False]",
    )


def case_aggregate_error_returns_503() -> None:
    app, rec, qm = _build_app()
    rec.start_raises = AggregateCaptureError(
        "AudioDeviceStart status=-10863", raw_status=-10863
    )
    r = _call(app, "POST", "/recording/start", {"mode": "online_meeting"})
    _check(r.status == 503, f"agg error code={r.status} body={r.text}")
    body = r.json()["detail"]
    _check(body["error"] == "aggregate_capture_failed", f"error={body}")
    _check(body["raw_status"] == -10863, f"raw_status={body}")
    _check(
        qm.recording_active is False,
        f"flag stuck True after failed agg start: history={qm.flag_history}",
    )


def case_happy_stop_creates_job() -> None:
    app, rec, qm = _build_app()
    r1 = _call(app, "POST", "/recording/start", {"mode": "online_meeting"})
    _check(r1.status == 200, f"start code={r1.status}")
    _check(qm.recording_active is True, "flag True after start")

    r2 = _call(app, "POST", "/recording/stop")
    _check(r2.status == 200, f"stop code={r2.status} body={r2.text}")
    body = r2.json()
    _check(body["channels"] == 2, f"channels={body['channels']}")
    _check(body["sample_rate"] == 48000, f"sample_rate={body['sample_rate']}")
    _check(body["mode"] == "online_meeting", f"mode={body['mode']}")
    _check(body["job_id"].startswith("job-"), f"job_id={body['job_id']}")
    _check(
        body["job_state"] == "queued",
        f"job_state={body['job_state']} — auto-confirm should queue the job",
    )
    _check(len(qm.confirm_calls) == 1, f"confirm_calls={qm.confirm_calls}")
    confirm = qm.confirm_calls[0]
    _check(
        confirm["job_ids"] == [body["job_id"]],
        f"confirm job_ids={confirm['job_ids']} expected [{body['job_id']}]",
    )
    _check(
        confirm["diarization_enabled"] is True,
        f"auto-confirm diarization_enabled={confirm['diarization_enabled']}",
    )
    _check(
        confirm["n_speakers_hint"] is None,
        f"auto-confirm n_speakers_hint={confirm['n_speakers_hint']}",
    )
    _check(
        confirm["user_was_not_alone_in_room"] is False,
        f"auto-confirm user_was_not_alone={confirm['user_was_not_alone_in_room']}",
    )
    _check(
        qm.recording_active is False,
        f"flag stuck True after happy stop: history={qm.flag_history}",
    )
    _check(qm.flag_history == [True, False], f"flag_history={qm.flag_history}")

    _check(len(qm.submit_calls) == 1, f"submit_calls={qm.submit_calls}")
    call = qm.submit_calls[0]
    _check(
        call["recording_mode"] == "online_meeting",
        f"submit recording_mode={call}",
    )
    _check(call["language"] == "ru", f"submit language={call}")
    _check(call["preset"] == "balanced", f"submit preset={call}")
    _check(
        "/recordings/" in call["file_path"],
        f"file_path not in recordings/: {call['file_path']}",
    )
    _check(
        Path(call["file_path"]).name.endswith("_online.wav"),
        f"online filename convention: {call['file_path']}",
    )

    s = _call(app, "GET", "/recording/status").json()
    _check(s["state"] == "idle", f"post-stop state={s['state']}")


def case_failed_state_auto_resets() -> None:
    app, rec, qm = _build_app()
    rec._state = "failed"
    rec._error = "PortAudioError('Internal PortAudio error', -9986)"
    r = _call(app, "POST", "/recording/start", {"mode": "online_meeting"})
    _check(r.status == 200, f"start from failed code={r.status} body={r.text}")
    _check(
        rec.get_status().state == "recording",
        f"state={rec.get_status().state} expected recording",
    )
    _check(qm.recording_active is True, "flag should be up: recording is live")


def case_transient_mic_error_retried() -> None:
    app, rec, qm = _build_app()
    rec.start_raises = PortAudioError(
        "Error opening InputStream: Internal PortAudio error", -9986
    )
    r = _call(app, "POST", "/recording/start", {"mode": "online_meeting"})
    _check(r.status == 200, f"retry start code={r.status} body={r.text}")
    _check(rec.start_calls == 2, f"start_calls={rec.start_calls} expected 2")
    _check(qm.recording_active is True, "flag should be up after recovered start")


def case_persistent_mic_error_503_and_flag_released() -> None:
    app, rec, qm = _build_app()
    rec.start_always_raises = PortAudioError(
        "Error opening InputStream: Internal PortAudio error", -9986
    )
    r = _call(app, "POST", "/recording/start", {"mode": "online_meeting"})
    _check(r.status == 503, f"mic fail code={r.status} body={r.text}")
    body = r.json()["detail"]
    _check(body["error"] == "mic_open_failed", f"error={body}")
    _check(
        rec.start_calls == 3,
        f"start_calls={rec.start_calls} expected 3 (1 + 2 retries)",
    )
    _check(
        qm.recording_active is False,
        f"flag stuck True after mic failure: history={qm.flag_history}",
    )


def case_stale_not_idle_409_releases_flag() -> None:
    # Race shape from the 2026-07-20 incident: start() answers
    # recorder_not_idle, but no recording is actually live (recorder sat
    # in "failed" and someone else lost the reset race). The flag must
    # come back down or the ASR queue stays paused until restart.
    class StuckRecorder(FakeRecorder):
        def reset_failed(self) -> bool:
            return False  # simulate losing the reset race

        def start(self, output_path: Path, mode: RecordingMode) -> None:
            with self._lock:
                self.start_calls += 1
                raise RuntimeError("recorder_not_idle: state=failed")

    app, rec, qm = _build_app()
    stuck = StuckRecorder()
    stuck._state = "failed"
    app.state.recorder = stuck
    r = _call(app, "POST", "/recording/start", {"mode": "online_meeting"})
    _check(r.status == 409, f"stale 409 code={r.status} body={r.text}")
    _check(
        qm.recording_active is False,
        f"flag stuck True on stale 409: history={qm.flag_history}",
    )


def case_in_person_filename_prefix() -> None:
    app, rec, qm = _build_app()
    r1 = _call(app, "POST", "/recording/start", {"mode": "in_person_meeting"})
    _check(r1.status == 200, f"in_person start code={r1.status}")
    r2 = _call(app, "POST", "/recording/stop")
    _check(r2.status == 200, f"in_person stop code={r2.status}")
    body = r2.json()
    _check(body["channels"] == 1, f"in_person channels={body['channels']}")
    _check(body["mode"] == "in_person_meeting", f"mode={body['mode']}")
    call = qm.submit_calls[0]
    _check(
        Path(call["file_path"]).name.endswith("_offline.wav"),
        f"in-person filename convention: {call['file_path']}",
    )


# ---- runner ---------------------------------------------------------


CASES: list[tuple[str, Any]] = [
    ("status_idle", case_status_idle),
    ("double_start_409", case_double_start_returns_409),
    ("stop_in_idle_409", case_stop_in_idle_returns_409),
    ("tcc_denied_403", case_tcc_denied_returns_403),
    ("tap_error_503", case_tap_error_returns_503),
    ("aggregate_error_503", case_aggregate_error_returns_503),
    ("happy_stop", case_happy_stop_creates_job),
    ("in_person_filename", case_in_person_filename_prefix),
    ("failed_state_auto_resets", case_failed_state_auto_resets),
    ("transient_mic_error_retried", case_transient_mic_error_retried),
    ("persistent_mic_error_503", case_persistent_mic_error_503_and_flag_released),
    ("stale_not_idle_409_releases_flag", case_stale_not_idle_409_releases_flag),
]


def main() -> int:
    failures: list[tuple[str, str]] = []
    for name, fn in CASES:
        try:
            fn()
            print(f"  OK    {name}")
        except SmokeFail as exc:
            print(f"  FAIL  {name}: {exc}")
            failures.append((name, str(exc)))
        except BaseException as exc:  # noqa: BLE001
            tb = traceback.format_exc()
            print(f"  ERR   {name}: {exc}\n{tb}")
            failures.append((name, f"{type(exc).__name__}: {exc}"))
    if failures:
        print(f"\nFAILED: {len(failures)} / {len(CASES)}")
        for n, m in failures:
            print(f"  - {n}: {m}")
        return 1
    print(f"\nOK: {len(CASES)} / {len(CASES)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
