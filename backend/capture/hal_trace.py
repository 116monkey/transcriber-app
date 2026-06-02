from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from typing import Any, Mapping, TextIO

from ..core.app_settings import get_current as _get_current_app_settings
from ..core.config import TAP_TRACE_LOG_PATH, ensure_dirs

_TRACE_ENV_VAR = "TAP_TRACE"
_lock = threading.Lock()
_file: TextIO | None = None


def is_tap_trace_enabled() -> bool:
    env = os.environ.get(_TRACE_ENV_VAR, "")
    if env != "":
        return env == "1"
    snapshot = _get_current_app_settings()
    if snapshot is None:
        return False
    return snapshot.debug_tap_trace


def _ensure_file() -> TextIO | None:
    global _file
    if _file is not None:
        return _file
    try:
        ensure_dirs()
        _file = open(TAP_TRACE_LOG_PATH, "a", encoding="utf-8", buffering=1)
    except OSError:
        _file = None
    return _file


def hal_trace(event: str, payload: Mapping[str, Any] | None = None) -> None:
    if not is_tap_trace_enabled():
        return
    with _lock:
        f = _ensure_file()
        if f is None:
            return
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "event": event,
            "payload": dict(payload or {}),
        }
        try:
            f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        except (OSError, TypeError, ValueError):
            pass
