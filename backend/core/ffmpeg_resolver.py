from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

from .logging_setup import get_logger, log_event

logger = get_logger("ffmpeg")

# Module-level cache so the resolution result is logged exactly once per
# process. Without this every call (capability_probe at startup + main.py
# init + any future caller) would re-emit ffmpeg_resolved into backend.log.
_LOGGED_ONCE = False

# Directories we've already prepended to $PATH this process. Lets
# _prepend_to_path() stay idempotent across the multiple resolver calls
# in create_app() (capability_probe + DI for QueueManager + defensive
# call in main.py) without growing PATH on every invocation.
_PATH_PREPENDED: set[str] = set()


def _prepend_to_path(executable_path: str) -> None:
    """Make the bundled ffmpeg directory visible via $PATH.

    Third-party libraries inside the backend process (notably
    mlx_whisper/audio.py: ``subprocess.run(["ffmpeg", ...])``) call
    ffmpeg by bare name and rely on $PATH. In a Finder / Login Item
    launch of the packaged .app, $PATH is the minimal GUI default
    (/usr/bin:/bin:/usr/sbin:/sbin) — Homebrew is NOT inherited —
    so the bare-name spawn fails with ENOENT 'ffmpeg' on the first
    transcribe call (mlx_whisper.audio.load_audio).

    Prepending the bundled ffmpeg's directory once per process makes
    those library-internal subprocesses resolve to the same binary the
    rest of the backend already uses through DI. Idempotent and
    harmless in dev (Homebrew remains on $PATH further down).
    """
    d = str(Path(executable_path).parent)
    if d in _PATH_PREPENDED:
        return
    current = os.environ.get("PATH", "")
    parts = current.split(os.pathsep) if current else []
    if d not in parts:
        os.environ["PATH"] = d + (os.pathsep + current if current else "")
    _PATH_PREPENDED.add(d)


def get_ffmpeg_executable() -> str | None:
    """Single source of truth for the ffmpeg binary path.

    Priority:
      1) FFMPEG_PATH env (Electron supervisor sets this in packaged builds
         to the bundled LGPL ffmpeg under .app/Contents/Resources/ffmpeg).
         The file must exist AND be executable; otherwise fall through.
      2) shutil.which("ffmpeg") — dev / system-installed fallback.

    Both _probe_ffmpeg (capability_probe) and backend/main.py call this so
    a single env/PATH change propagates to every downstream consumer
    (FfmpegPreprocessor, MlxTranscriber). Do NOT add another shutil.which
    call elsewhere — route through here.
    """
    global _LOGGED_ONCE
    env_path = os.environ.get("FFMPEG_PATH")
    if env_path:
        p = Path(env_path)
        if p.is_file() and os.access(p, os.X_OK):
            _prepend_to_path(str(p))
            if not _LOGGED_ONCE:
                log_event(
                    logger,
                    "ffmpeg_resolved",
                    {"source": "env", "path": str(p)},
                )
                _LOGGED_ONCE = True
            return str(p)
        if not _LOGGED_ONCE:
            log_event(
                logger,
                "ffmpeg_env_path_invalid",
                {
                    "path": env_path,
                    "exists": p.exists(),
                    "is_file": p.is_file(),
                    "executable": p.is_file() and os.access(p, os.X_OK),
                },
                level=logging.WARNING,
            )
            # Don't flip _LOGGED_ONCE here — we still want to log the
            # successful PATH fallback below as the actual resolution.

    path = shutil.which("ffmpeg")
    if path:
        _prepend_to_path(path)
    if not _LOGGED_ONCE:
        log_event(
            logger,
            "ffmpeg_resolved",
            {"source": "PATH" if path else "missing", "path": path},
        )
        _LOGGED_ONCE = True
    return path
