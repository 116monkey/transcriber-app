from __future__ import annotations

from pathlib import Path

APP_NAME = "TranscriberApp"
APP_VERSION = "0.1.0"

BACKEND_HOST = "127.0.0.1"
BACKEND_PORT = 8765

MODEL_NAME = "mlx-community/whisper-large-v3-turbo"
ASR_ENGINE = "mlx-whisper"

MIN_MACOS_FOR_PROCESS_TAP = (14, 2)

AGGREGATE_UID_PREFIX = "transcriber-app-tap-"

APP_SUPPORT_DIR = Path.home() / "Library" / "Application Support" / APP_NAME
LOGS_DIR = APP_SUPPORT_DIR / "logs"
BACKEND_LOG_PATH = LOGS_DIR / "backend.log"
TAP_TRACE_LOG_PATH = LOGS_DIR / "tap_trace.log"

DIAGNOSTIC_LOG_TAIL_BYTES = 5 * 1024 * 1024

HF_CACHE_MODEL_DIR = (
    Path.home()
    / ".cache"
    / "huggingface"
    / "hub"
    / "models--mlx-community--whisper-large-v3-turbo"
)

NETWORK_PROBE_TIMEOUT_SECONDS = 3.0
NETWORK_PROBE_HOSTS = {
    "huggingface_reachable": ("huggingface.co", 443),
    "modelscope_reachable": ("www.modelscope.cn", 443),
}


def ensure_dirs() -> None:
    APP_SUPPORT_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
