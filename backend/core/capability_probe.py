from __future__ import annotations

import logging
import platform
import re
import socket
import subprocess
from typing import Any

from ..asr.model_policy import HF_HUB_CACHE
from ..capture.aggregate_cleanup import get_default_output_device_name
from .config import (
    ASR_ENGINE,
    HF_CACHE_MODEL_DIR,
    LOGS_DIR,
    MIN_MACOS_FOR_PROCESS_TAP,
    MODEL_NAME,
    NETWORK_PROBE_HOSTS,
    NETWORK_PROBE_TIMEOUT_SECONDS,
)
from .ffmpeg_resolver import get_ffmpeg_executable
from .logging_setup import get_logger, log_event
from .storage import EXPORTS_DIR

logger = get_logger("core.capability_probe")


_MIC_AUTH_STATUS_MAP = {
    0: "not_determined",
    1: "restricted",
    2: "denied",
    3: "authorized",
}


def _parse_mac_version(raw: str) -> tuple[int, int, int]:
    parts = (raw or "0").split(".")
    nums: list[int] = []
    for p in parts[:3]:
        try:
            nums.append(int(p))
        except ValueError:
            nums.append(0)
    while len(nums) < 3:
        nums.append(0)
    return nums[0], nums[1], nums[2]


def _probe_os() -> dict:
    raw_version, _, _ = platform.mac_ver()
    if not raw_version:
        try:
            raw_version = subprocess.run(
                ["sw_vers", "-productVersion"],
                capture_output=True,
                text=True,
                timeout=2.0,
                check=False,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            raw_version = ""

    is_apple_silicon = platform.machine() == "arm64"
    return {
        "name": "macOS",
        "version": raw_version or "unknown",
        "is_apple_silicon": is_apple_silicon,
        "_parsed": _parse_mac_version(raw_version),
    }


def _process_tap_supported(os_info: dict) -> bool:
    if not os_info.get("is_apple_silicon"):
        return False
    parsed = os_info.get("_parsed") or (0, 0, 0)
    return (parsed[0], parsed[1]) >= MIN_MACOS_FOR_PROCESS_TAP


def _probe_mic_permission() -> str:
    try:
        from AVFoundation import AVCaptureDevice, AVMediaTypeAudio  # type: ignore
    except Exception as e:
        log_event(
            logger,
            "avfoundation_import_failed",
            {"error": repr(e)},
            level=logging.WARNING,
        )
        return "unknown"
    try:
        status = AVCaptureDevice.authorizationStatusForMediaType_(AVMediaTypeAudio)
    except Exception as e:
        log_event(
            logger,
            "mic_permission_probe_failed",
            {"error": repr(e)},
            level=logging.WARNING,
        )
        return "unknown"
    return _MIC_AUTH_STATUS_MAP.get(int(status), "unknown")


def _probe_ffmpeg() -> dict:
    # Resolve via the shared ffmpeg_resolver so prod (FFMPEG_PATH env set
    # by Electron supervisor → bundled binary) and dev (shutil.which from
    # system PATH) go through one code path. Anything that reads
    # capabilities["tools"]["ffmpeg_path"] OR calls get_ffmpeg_executable()
    # directly will see the same value.
    path = get_ffmpeg_executable()
    if not path:
        return {"ffmpeg_path": None, "ffmpeg_version": None}
    version: str | None = None
    try:
        proc = subprocess.run(
            [path, "-version"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        first_line = (proc.stdout or "").splitlines()[0] if proc.stdout else ""
        m = re.match(r"^ffmpeg version (\S+)", first_line)
        if m:
            version = m.group(1)
    except (OSError, subprocess.SubprocessError) as e:
        log_event(
            logger,
            "ffmpeg_version_probe_failed",
            {"path": path, "error": repr(e)},
            level=logging.WARNING,
        )
    return {"ffmpeg_path": path, "ffmpeg_version": version}


def _probe_model_in_cache() -> bool:
    snapshots = HF_CACHE_MODEL_DIR / "snapshots"
    if not snapshots.is_dir():
        return False
    for entry in snapshots.iterdir():
        if entry.is_dir() and any(entry.iterdir()):
            return True
    return False


def _tcp_ping(host: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except (OSError, socket.timeout):
        return False


def _probe_network() -> dict:
    result: dict[str, bool] = {}
    for key, (host, port) in NETWORK_PROBE_HOSTS.items():
        reachable = _tcp_ping(host, port, NETWORK_PROBE_TIMEOUT_SECONDS)
        result[key] = reachable
        log_event(
            logger,
            "network_probe",
            {"target": key, "host": host, "port": port, "reachable": reachable},
        )
    return result


def run_capability_probe(phantom_cleanup_result: dict | None = None) -> dict[str, Any]:
    log_event(logger, "capability_probe_start", {})

    os_info = _probe_os()
    process_tap = _process_tap_supported(os_info)
    mic_status = _probe_mic_permission()
    default_output = get_default_output_device_name()
    ffmpeg = _probe_ffmpeg()
    model_in_cache = _probe_model_in_cache()
    network = _probe_network()

    phantom_count = 0
    if isinstance(phantom_cleanup_result, dict):
        phantom_count = int(phantom_cleanup_result.get("removed", 0))

    capabilities: dict[str, Any] = {
        "os": {
            "name": os_info["name"],
            "version": os_info["version"],
            "is_apple_silicon": os_info["is_apple_silicon"],
        },
        "audio": {
            "process_tap_supported": process_tap,
            "mic_permission_granted": mic_status,
            "default_output_device": default_output,
            "phantom_aggregates_cleaned": phantom_count,
        },
        "asr": {
            "engine": ASR_ENGINE,
            "model_in_cache": model_in_cache,
            "model_name": MODEL_NAME,
        },
        "tools": {
            "ffmpeg_path": ffmpeg["ffmpeg_path"],
            "ffmpeg_version": ffmpeg["ffmpeg_version"],
        },
        "network": {
            "huggingface_reachable": network.get("huggingface_reachable", False),
            "modelscope_reachable": network.get("modelscope_reachable", False),
        },
        "paths": {
            "models_dir": str(HF_HUB_CACHE),
            "logs_dir": str(LOGS_DIR),
            "transcripts_dir": str(EXPORTS_DIR),
        },
    }

    log_event(
        logger,
        "capability_probe_done",
        {
            "os_version": os_info["version"],
            "is_apple_silicon": os_info["is_apple_silicon"],
            "process_tap_supported": process_tap,
            "mic_permission_granted": mic_status,
            "ffmpeg_found": ffmpeg["ffmpeg_path"] is not None,
            "model_in_cache": model_in_cache,
            "phantom_aggregates_cleaned": phantom_count,
        },
    )
    return capabilities
