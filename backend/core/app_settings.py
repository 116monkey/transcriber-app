"""User-mutable application settings persisted to disk.

The settings file at storage.APP_SETTINGS_PATH is a JSON document
matching the AppSettings schema. Unknown fields are tolerated (forward
compatibility — future versions may add fields without bumping
app_settings_version). Missing fields fall back to defaults.

AppSettingsManager owns the in-memory snapshot and serialises mutations
through a single lock. Reads are lock-free: get() returns a reference
to the current frozen snapshot, which patch() replaces (never mutates)
via Pydantic model_copy.

A module-level get_current() accessor exists for callers outside the
FastAPI request lifecycle (notably backend.capture.hal_trace). Returns
None before create_app() has called set_global().
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

from pydantic import BaseModel, ConfigDict, StrictBool, field_validator

from .atomic_io import atomic_write_text
from .logging_setup import get_logger, log_event

logger = get_logger("core.app_settings")


class AppSettings(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    app_settings_version: int = 1
    debug_tap_trace: StrictBool = False
    # Auto-start recording when a SaluteJazz meeting is detected by
    # capture/jazz_watcher.py. Stop is always manual.
    jazz_autorecord_enabled: StrictBool = True
    # Empty string means "use the default RECORDINGS_DIR from storage.py".
    # Resolution happens lazily in storage.get_effective_recordings_dir();
    # existence/writability check happens in api/recording.py at
    # start-of-recording — we never silently create custom dirs.
    recordings_dir: str = ""

    @field_validator("recordings_dir")
    @classmethod
    def _validate_recordings_dir(cls, v: str) -> str:
        if v == "":
            return v
        if not Path(v).is_absolute():
            raise ValueError("recordings_dir must be an absolute path or empty string")
        return v


class AppSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    debug_tap_trace: StrictBool | None = None
    jazz_autorecord_enabled: StrictBool | None = None
    recordings_dir: str | None = None

    @field_validator("recordings_dir")
    @classmethod
    def _validate_recordings_dir(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return v
        if not Path(v).is_absolute():
            raise ValueError("recordings_dir must be an absolute path or empty string")
        return v


class AppSettingsManager:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._snapshot: AppSettings = AppSettings()

    def load(self) -> AppSettings:
        """Read from disk; fall back to defaults on missing / unreadable /
        unparseable file. A corrupted file is NOT rewritten — it stays on
        disk for post-mortem. The next successful patch() replaces it
        atomically."""
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            log_event(
                logger,
                "app_settings_file_missing",
                {"path": str(self._path)},
            )
            self._snapshot = AppSettings()
            return self._snapshot
        except OSError as e:
            log_event(
                logger,
                "app_settings_load_failed",
                {"path": str(self._path), "error": repr(e)},
                level=logging.WARNING,
            )
            self._snapshot = AppSettings()
            return self._snapshot

        try:
            data = json.loads(raw)
            self._snapshot = AppSettings.model_validate(data)
        except (json.JSONDecodeError, ValueError) as e:
            log_event(
                logger,
                "app_settings_parse_failed",
                {"path": str(self._path), "error": repr(e)},
                level=logging.WARNING,
            )
            self._snapshot = AppSettings()
        return self._snapshot

    def get(self) -> AppSettings:
        return self._snapshot

    def patch(self, p: AppSettingsPatch) -> AppSettings:
        with self._lock:
            updates = p.model_dump(exclude_none=True)
            merged = self._snapshot.model_copy(update=updates)
            payload = merged.model_dump_json(indent=2)
            self._path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(self._path, payload)
            self._snapshot = merged
            log_event(
                logger,
                "app_settings_patched",
                {"fields": sorted(updates.keys())},
            )
        return self._snapshot


_global: AppSettingsManager | None = None


def set_global(manager: AppSettingsManager) -> None:
    """Register the process-wide manager. Intended to be called once,
    from backend.main.create_app(). Tests may rebind via this function."""
    global _global
    _global = manager


def get_current() -> AppSettings | None:
    """Returns the current in-memory snapshot, or None if the manager
    has not yet been registered via set_global()."""
    if _global is None:
        return None
    return _global.get()
