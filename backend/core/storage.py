from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from . import app_settings as _app_settings_module
from .config import APP_SUPPORT_DIR, LOGS_DIR

INPUTS_DIR = APP_SUPPORT_DIR / "inputs"
RECORDINGS_DIR = APP_SUPPORT_DIR / "recordings"
PREPROCESSED_DIR = APP_SUPPORT_DIR / "preprocessed"
TRANSCRIPTS_DIR = APP_SUPPORT_DIR / "transcripts"
EXPORTS_DIR = APP_SUPPORT_DIR / "exports"
CACHE_DIR = APP_SUPPORT_DIR / "cache"
DIAGNOSTICS_DIR = APP_SUPPORT_DIR / "diagnostics"

JOBS_STATE_PATH = APP_SUPPORT_DIR / "jobs_state.json"
APP_SETTINGS_PATH = APP_SUPPORT_DIR / "app_settings.json"

_ALL_DIRS = (
    APP_SUPPORT_DIR,
    INPUTS_DIR,
    RECORDINGS_DIR,
    PREPROCESSED_DIR,
    TRANSCRIPTS_DIR,
    EXPORTS_DIR,
    LOGS_DIR,
    CACHE_DIR,
    DIAGNOSTICS_DIR,
)


def ensure_app_dirs() -> None:
    for directory in _ALL_DIRS:
        directory.mkdir(parents=True, exist_ok=True)


def get_app_dir() -> Path:
    return APP_SUPPORT_DIR


def get_inputs_dir() -> Path:
    return INPUTS_DIR


def get_recordings_dir() -> Path:
    return RECORDINGS_DIR


def get_effective_recordings_dir() -> Path:
    """Resolve the active recordings target.

    Returns the user-configured AppSettings.recordings_dir when set
    (non-empty), otherwise the default RECORDINGS_DIR. Does NOT verify
    existence or writability — that's api/recording.py's responsibility
    at start-of-recording. The default dir is always created by
    ensure_app_dirs(); custom dirs must be provisioned by the user.

    Returns RECORDINGS_DIR when AppSettings has not been loaded yet
    (set_global not called) — safe fallback during early startup.
    """
    snapshot = _app_settings_module.get_current()
    if snapshot is not None and snapshot.recordings_dir:
        return Path(snapshot.recordings_dir)
    return RECORDINGS_DIR


def get_preprocessed_dir() -> Path:
    return PREPROCESSED_DIR


def get_transcripts_dir() -> Path:
    return TRANSCRIPTS_DIR


def get_exports_dir() -> Path:
    return EXPORTS_DIR


def get_logs_dir() -> Path:
    return LOGS_DIR


def get_cache_dir() -> Path:
    return CACHE_DIR


def get_diagnostics_dir() -> Path:
    return DIAGNOSTICS_DIR


def get_jobs_state_path() -> Path:
    return JOBS_STATE_PATH


def get_app_settings_path() -> Path:
    return APP_SETTINGS_PATH


_FORBIDDEN_FS_CHARS = re.compile(r'[\\/:*?"<>|]')


def _sanitize_filename(name: str) -> str:
    cleaned = _FORBIDDEN_FS_CHARS.sub("_", name).strip()
    return cleaned or "file"


def unique_path(target_dir: Path, filename: str) -> Path:
    """Return a path inside target_dir whose basename does not yet exist.

    Collisions get suffixed " (1)", " (2)", ... before the extension.
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_name = _sanitize_filename(filename)
    candidate = target_dir / safe_name
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    counter = 1
    while True:
        candidate = target_dir / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def safe_copy_to_inputs(src: Path) -> Path:
    """Copy src into INPUTS_DIR under a date-stamped name.

    Target basename is YYYY-MM-DD_HH.MM.SS<ext> derived from src's mtime
    (which on iPhone-imported files equals the recording moment). The
    extension is lower-cased; an extensionless source yields a name with
    no suffix. Collisions go through unique_path's " (1)", " (2)" tail.

    Returns the destination path actually written.
    """
    import shutil

    if not src.is_file():
        raise FileNotFoundError(f"Source file does not exist: {src}")
    stamp = datetime.fromtimestamp(src.stat().st_mtime).strftime("%Y-%m-%d_%H.%M.%S")
    dest_name = f"{stamp}{src.suffix.lower()}"
    dest = unique_path(INPUTS_DIR, dest_name)
    shutil.copy2(src, dest)
    return dest


ensure_app_dirs()
