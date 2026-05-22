from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any, Mapping

from .config import BACKEND_LOG_PATH, ensure_dirs

_LOGGER_ROOT = "transcriber"
_configured = False


class JsonLineFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        event = getattr(record, "event", None) or record.getMessage()
        payload = getattr(record, "payload", None)
        if not isinstance(payload, Mapping):
            payload = {}

        module = record.name
        if module.startswith(_LOGGER_ROOT + "."):
            module = module[len(_LOGGER_ROOT) + 1 :]
        elif module == _LOGGER_ROOT:
            module = "root"

        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "module": module,
            "event": event,
            "payload": dict(payload),
        }
        if record.exc_info:
            entry["payload"]["exc"] = self.formatException(record.exc_info)
        try:
            return json.dumps(entry, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            entry["payload"] = {"repr": repr(payload)}
            return json.dumps(entry, ensure_ascii=False, default=str)


def configure_logging() -> None:
    global _configured
    if _configured:
        return

    ensure_dirs()

    formatter = JsonLineFormatter()

    file_handler = logging.FileHandler(BACKEND_LOG_PATH, encoding="utf-8")
    file_handler.setFormatter(formatter)

    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setFormatter(formatter)

    logger = logging.getLogger(_LOGGER_ROOT)
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    logger.addHandler(file_handler)
    logger.addHandler(stderr_handler)
    logger.propagate = False

    _configured = True


def get_logger(name: str) -> logging.Logger:
    if name == _LOGGER_ROOT or name.startswith(_LOGGER_ROOT + "."):
        return logging.getLogger(name)
    return logging.getLogger(f"{_LOGGER_ROOT}.{name}")


def log_event(
    logger: logging.Logger,
    event: str,
    payload: Mapping[str, Any] | None = None,
    level: int = logging.INFO,
) -> None:
    logger.log(level, event, extra={"event": event, "payload": payload or {}})
