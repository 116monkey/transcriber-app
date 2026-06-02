from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

from .capability_probe import run_capability_probe
from .config import (
    APP_VERSION,
    BACKEND_LOG_PATH,
    DIAGNOSTIC_LOG_TAIL_BYTES,
    TAP_TRACE_LOG_PATH,
)
from .storage import get_diagnostics_dir


def build_diagnostic_bundle(app_state: Any) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    filename = f"transcriber-diagnostics-{ts}.zip"
    diag_dir = get_diagnostics_dir()
    diag_dir.mkdir(parents=True, exist_ok=True)
    final_path = diag_dir / filename
    tmp_path = diag_dir / f".{filename}.tmp"

    try:
        with ZipFile(tmp_path, "w", ZIP_DEFLATED) as z:
            _write_capabilities(z, app_state)
            _write_app_settings(z, app_state)
            _write_app_version(z)
            _write_log_tail(z, "logs/backend.log", BACKEND_LOG_PATH)
            _write_tap_trace_log(z)
        os.replace(tmp_path, final_path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return final_path


def _dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)


def _write_capabilities(z: ZipFile, app_state: Any) -> None:
    try:
        phantom = getattr(app_state, "phantom_cleanup", None)
        capabilities = run_capability_probe(phantom)
        z.writestr("capabilities.json", _dumps(capabilities))
    except Exception as e:
        z.writestr("capabilities.json", _dumps({"error": repr(e)}))


def _write_app_settings(z: ZipFile, app_state: Any) -> None:
    try:
        manager = app_state.app_settings
        snapshot = manager.get().model_dump()
        z.writestr("app_settings.json", _dumps(snapshot))
    except Exception as e:
        z.writestr("app_settings.json", _dumps({"error": repr(e)}))


def _write_app_version(z: ZipFile) -> None:
    try:
        z.writestr("app_version.json", _dumps({"version": APP_VERSION}))
    except Exception as e:
        z.writestr("app_version.json", _dumps({"error": repr(e)}))


def _write_log_tail(z: ZipFile, arcname: str, path: Path) -> None:
    try:
        data = _tail_file(path, DIAGNOSTIC_LOG_TAIL_BYTES)
        z.writestr(arcname, data)
    except Exception as e:
        z.writestr(arcname, f"--- tail failed: {e!r} ---\n".encode("utf-8"))


def _write_tap_trace_log(z: ZipFile) -> None:
    try:
        if not TAP_TRACE_LOG_PATH.exists():
            return
        if TAP_TRACE_LOG_PATH.stat().st_size == 0:
            return
    except OSError:
        return
    _write_log_tail(z, "logs/tap_trace.log", TAP_TRACE_LOG_PATH)


def _tail_file(path: Path, max_bytes: int) -> bytes:
    size = path.stat().st_size
    if size <= max_bytes:
        return path.read_bytes()
    with path.open("rb") as f:
        f.seek(size - max_bytes)
        chunk = f.read()
    nl = chunk.find(b"\n")
    if nl == -1:
        return chunk
    return chunk[nl + 1 :]
