import multiprocessing

if __name__ == "__main__":
    multiprocessing.freeze_support()

import os
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

from backend.api.diagnostics import router as diagnostics_router  # noqa: E402
from backend.api.export import router as export_router  # noqa: E402
from backend.api.jobs import router as jobs_router  # noqa: E402
from backend.api.models import router as models_router  # noqa: E402
from backend.api.recording import router as recording_router  # noqa: E402
from backend.api.settings import router as settings_router  # noqa: E402
from backend.api.transcripts import router as transcripts_router  # noqa: E402
from backend.capture.aggregate_cleanup import cleanup_phantom_aggregates  # noqa: E402
from backend.capture.hal_trace import is_tap_trace_enabled  # noqa: E402
from backend.capture.jazz_watcher import JazzMeetingWatcher  # noqa: E402
from backend.capture.recorder import Recorder  # noqa: E402
from backend.core import storage  # noqa: E402
from backend.core.app_settings import (  # noqa: E402
    AppSettingsManager,
    set_global as set_app_settings_global,
)
from backend.core.capability_probe import run_capability_probe  # noqa: E402
from backend.core.config import APP_VERSION, BACKEND_HOST, BACKEND_PORT  # noqa: E402
from backend.core.ffmpeg_resolver import get_ffmpeg_executable  # noqa: E402
from backend.core.logging_setup import (  # noqa: E402
    configure_logging,
    get_logger,
    log_event,
)
from backend.core.queue_manager import QueueManager  # noqa: E402


def create_app() -> FastAPI:
    configure_logging()
    storage.ensure_app_dirs()
    logger = get_logger("main")
    log_event(
        logger,
        "backend_start",
        {
            "version": APP_VERSION,
            "host": BACKEND_HOST,
            "port": BACKEND_PORT,
            "tap_trace": is_tap_trace_enabled(),
        },
    )

    # Load persisted app settings before phantom_cleanup / capability_probe
    # so any code path that reads is_tap_trace_enabled() during startup
    # sees the merged env + persisted view (env still wins; see hal_trace).
    app_settings_manager = AppSettingsManager(storage.get_app_settings_path())
    loaded_snapshot = app_settings_manager.load()
    set_app_settings_global(app_settings_manager)
    log_event(
        logger,
        "app_settings_loaded",
        {"snapshot": loaded_snapshot.model_dump()},
    )

    phantom_result = cleanup_phantom_aggregates()
    capabilities = run_capability_probe(phantom_result)

    app = FastAPI(title="TranscriberApp Backend", version=APP_VERSION)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type"],
    )
    app.state.capabilities = capabilities
    app.state.phantom_cleanup = phantom_result
    app.state.app_settings = app_settings_manager
    # Same resolver as _probe_ffmpeg so prod (FFMPEG_PATH env from
    # Electron supervisor) and dev (system PATH) propagate identically
    # to FfmpegPreprocessor / MlxTranscriber via QueueManager DI.
    # capabilities["tools"]["ffmpeg_path"] is informational (UI/diagnostics).
    ffmpeg_path = get_ffmpeg_executable()
    use_mock_engine = os.environ.get("TRANSCRIBER_USE_MOCK_ENGINE") == "1"
    app.state.queue_manager = QueueManager(
        ffmpeg_path=ffmpeg_path,
        use_mock_engine=use_mock_engine,
    )
    # Single shared Recorder for the whole process. Holds HAL handles
    # during recording — must NOT be reconstructed per request. The
    # constructor is HAL-free (locks + None fields, recorder.py:68-90);
    # HAL setup only happens inside start().
    app.state.recorder = Recorder()

    # Defensive: ensure $PATH has the bundled ffmpeg's directory
    # prepended BEFORE the lifespan startup hook spins up the queue
    # worker. The capability_probe at line 70 already triggers this via
    # _probe_ffmpeg → get_ffmpeg_executable → _prepend_to_path, so this
    # call is redundant in current ordering — but it codifies the
    # invariant "PATH augmented before any transcribe path can run"
    # against future refactors that might reorder create_app().
    # Idempotent via _PATH_PREPENDED in ffmpeg_resolver. The class of
    # bug this guards against: mlx_whisper/audio.py calls ffmpeg by
    # bare name via subprocess; in a Finder/Login Item GUI launch
    # Homebrew is not on $PATH, so without the prepend the first
    # transcribe dies with ENOENT 'ffmpeg'.
    get_ffmpeg_executable()

    # Auto-start of Jazz meeting recordings. POSTs to our own
    # /recording/start on 127.0.0.1 (same surface as the Electron tray),
    # so it must only run while the server is actually serving.
    app.state.jazz_watcher = JazzMeetingWatcher(
        base_url=f"http://{BACKEND_HOST}:{BACKEND_PORT}"
    )

    @app.on_event("startup")
    async def _start_queue() -> None:
        await app.state.queue_manager.start()
        await app.state.jazz_watcher.start()

    @app.on_event("shutdown")
    async def _stop_queue() -> None:
        await app.state.jazz_watcher.stop()
        await app.state.queue_manager.stop()

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "version": APP_VERSION}

    app.include_router(settings_router)
    app.include_router(diagnostics_router)
    app.include_router(jobs_router)
    app.include_router(models_router)
    app.include_router(export_router)
    app.include_router(transcripts_router)
    app.include_router(recording_router)

    log_event(
        logger,
        "backend_ready",
        {
            "endpoints": [
                "/health",
                "/settings",
                "/settings/capabilities",
                "/diagnostics/bundle",
                "/jobs",
                "/jobs/confirm",
                "/jobs/{job_id}/cancel",
                "/models/status",
                "/models/install",
                "/models/verify",
                "/transcripts/{job_id}/speaker-name",
                "/export/{job_id}/markdown",
                "/export/{job_id}/json",
                "/export/{job_id}/save_markdown",
                "/recording/start",
                "/recording/stop",
                "/recording/status",
            ]
        },
    )
    return app


def main() -> None:
    import uvicorn

    app = create_app()
    uvicorn.run(
        app,
        host=BACKEND_HOST,
        port=BACKEND_PORT,
        log_level="warning",
        access_log=False,
    )


if __name__ == "__main__":
    main()
