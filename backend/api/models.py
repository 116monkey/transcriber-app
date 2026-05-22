"""Model Manager HTTP API.

GET  /models/status              -> presets installed/missing + network reachability
POST /models/install             -> kicks off background three-tier install, returns task_id
GET  /models/install/{task_id}   -> install task progress
POST /models/verify              -> checks critical files (and sha256 once we populate hashes)

Three-tier strategy inside the background task:
  1. HuggingFace Hub via huggingface_hub.snapshot_download
  2. ModelScope mirror via requests
  3. Manual placement — return file list + target dir for the user
"""

from __future__ import annotations

import asyncio
import logging
import socket
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from ..asr import model_policy
from ..core.config import NETWORK_PROBE_HOSTS, NETWORK_PROBE_TIMEOUT_SECONDS
from ..core.logging_setup import get_logger, log_event

router = APIRouter(prefix="/models")
logger = get_logger("api.models")

InstallState = Literal["pending", "downloading", "installed", "failed", "manual_required"]


@dataclass
class _InstallTask:
    task_id: str
    preset: model_policy.Preset
    model_id: str
    state: InstallState = "pending"
    percent: int | None = None
    tried: list[str] = field(default_factory=list)
    error: str | None = None
    manual: dict | None = None


class _InstallRegistry:
    def __init__(self) -> None:
        self._tasks: dict[str, _InstallTask] = {}
        self._lock = threading.Lock()

    def create(self, preset: model_policy.Preset) -> _InstallTask:
        task = _InstallTask(
            task_id=str(uuid.uuid4()),
            preset=preset,
            model_id=model_policy.model_id_for(preset),
        )
        with self._lock:
            self._tasks[task.task_id] = task
        return task

    def get(self, task_id: str) -> _InstallTask | None:
        with self._lock:
            return self._tasks.get(task_id)

    def update(self, task_id: str, **fields) -> None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            for k, v in fields.items():
                setattr(task, k, v)


_registry = _InstallRegistry()


class ModelsStatusResponse(BaseModel):
    installed: list[str]
    missing: list[str]
    network: dict[str, bool]


class InstallRequest(BaseModel):
    preset: Literal["fast", "balanced", "max_quality"]


class InstallStartedResponse(BaseModel):
    task_id: str
    preset: str
    state: InstallState


class InstallStatusResponse(BaseModel):
    task_id: str
    preset: str
    model_id: str
    state: InstallState
    percent: int | None = None
    tried: list[str]
    error: str | None = None
    manual: dict | None = None


class VerifyRequest(BaseModel):
    preset: Literal["fast", "balanced", "max_quality"]


class VerifyFileResult(BaseModel):
    name: str
    present: bool
    sha256_match: bool | None = None


class VerifyResponse(BaseModel):
    preset: str
    model_id: str
    ok: bool
    files: list[VerifyFileResult]


def _tcp_ping(host: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except (OSError, socket.timeout):
        return False


def _network_status() -> dict[str, bool]:
    out: dict[str, bool] = {}
    for key, (host, port) in NETWORK_PROBE_HOSTS.items():
        short = "hf" if "huggingface" in key else "modelscope" if "modelscope" in key else key
        out[short] = _tcp_ping(host, port, NETWORK_PROBE_TIMEOUT_SECONDS)
    return out


@router.get("/status", response_model=ModelsStatusResponse)
def get_status() -> ModelsStatusResponse:
    return ModelsStatusResponse(
        installed=[p.value for p in model_policy.installed_presets()],
        missing=[p.value for p in model_policy.missing_presets()],
        network=_network_status(),
    )


@router.post("/install", response_model=InstallStartedResponse, status_code=status.HTTP_202_ACCEPTED)
async def post_install(payload: InstallRequest) -> InstallStartedResponse:
    preset = model_policy.Preset(payload.preset)
    if model_policy.is_model_in_cache(model_policy.model_id_for(preset)):
        task = _registry.create(preset)
        _registry.update(task.task_id, state="installed", percent=100)
        log_event(logger, "model_install_skipped_already_cached",
                  {"preset": preset.value, "model_id": task.model_id, "task_id": task.task_id})
        return InstallStartedResponse(task_id=task.task_id, preset=preset.value, state="installed")

    task = _registry.create(preset)
    log_event(logger, "model_install_started",
              {"task_id": task.task_id, "preset": preset.value, "model_id": task.model_id})
    asyncio.create_task(_run_install_task(task.task_id))
    return InstallStartedResponse(task_id=task.task_id, preset=preset.value, state=task.state)


@router.get("/install/{task_id}", response_model=InstallStatusResponse)
def get_install(task_id: str) -> InstallStatusResponse:
    task = _registry.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="install_task_not_found")
    return InstallStatusResponse(
        task_id=task.task_id,
        preset=task.preset.value,
        model_id=task.model_id,
        state=task.state,
        percent=task.percent,
        tried=list(task.tried),
        error=task.error,
        manual=task.manual,
    )


@router.post("/verify", response_model=VerifyResponse)
def post_verify(payload: VerifyRequest) -> VerifyResponse:
    preset = model_policy.Preset(payload.preset)
    model_id = model_policy.model_id_for(preset)
    snap = model_policy._resolve_snapshot_dir(model_id)
    expected_hashes = model_policy.expected_sha256(model_id)
    files: list[VerifyFileResult] = []
    all_ok = True
    for name in model_policy.critical_files(model_id):
        if snap is None:
            files.append(VerifyFileResult(name=name, present=False))
            all_ok = False
            continue
        target = snap / name
        present = target.exists()
        sha_match: bool | None = None
        if present and name in expected_hashes:
            sha_match = model_policy.file_sha256(target) == expected_hashes[name]
        if not present or (sha_match is False):
            all_ok = False
        files.append(VerifyFileResult(name=name, present=present, sha256_match=sha_match))
    return VerifyResponse(preset=preset.value, model_id=model_id, ok=all_ok, files=files)


async def _run_install_task(task_id: str) -> None:
    task = _registry.get(task_id)
    if task is None:
        return
    _registry.update(task_id, state="downloading")
    try:
        await asyncio.to_thread(_try_hf, task_id)
        if _registry.get(task_id).state == "installed":
            return
        await asyncio.to_thread(_try_modelscope, task_id)
        if _registry.get(task_id).state == "installed":
            return
        _set_manual_required(task_id)
    except Exception as exc:  # noqa: BLE001 — last-resort guard
        log_event(logger, "model_install_unexpected",
                  {"task_id": task_id, "error": repr(exc)}, level=logging.ERROR)
        _registry.update(task_id, state="failed", error=str(exc))


def _try_hf(task_id: str) -> None:
    task = _registry.get(task_id)
    if task is None:
        return
    task.tried.append("hf")
    log_event(logger, "model_install_tier_start",
              {"task_id": task_id, "tier": "hf", "model_id": task.model_id})
    try:
        from huggingface_hub import snapshot_download

        snapshot_download(
            repo_id=task.model_id,
            cache_dir=str(model_policy.HF_HUB_CACHE),
            etag_timeout=60,
        )
    except Exception as exc:  # noqa: BLE001 — network errors of many shapes
        log_event(logger, "model_install_tier_failed",
                  {"task_id": task_id, "tier": "hf", "error": repr(exc)},
                  level=logging.WARNING)
        return
    if model_policy.is_model_in_cache(task.model_id):
        _registry.update(task_id, state="installed", percent=100)
        log_event(logger, "model_install_complete",
                  {"task_id": task_id, "tier": "hf", "model_id": task.model_id})


def _try_modelscope(task_id: str) -> None:
    task = _registry.get(task_id)
    if task is None:
        return
    task.tried.append("modelscope")
    log_event(logger, "model_install_tier_start",
              {"task_id": task_id, "tier": "modelscope", "model_id": task.model_id})
    try:
        import requests
        from requests.adapters import HTTPAdapter
        from urllib3.util.retry import Retry

        session = requests.Session()
        retry = Retry(total=3, backoff_factor=1.5,
                      status_forcelist=[429, 500, 502, 503, 504],
                      allowed_methods=["GET"])
        session.mount("https://", HTTPAdapter(max_retries=retry))

        snapshot_root = model_policy.hf_cache_dir_for(task.model_id) / "snapshots" / "modelscope"
        snapshot_root.mkdir(parents=True, exist_ok=True)
        for name in model_policy.critical_files(task.model_id):
            url = (
                f"https://www.modelscope.cn/api/v1/models/{task.model_id}/repo"
                f"?Revision=master&FilePath={name}"
            )
            target = snapshot_root / name
            with session.get(url, stream=True, timeout=60) as r:
                r.raise_for_status()
                with target.open("wb") as f:
                    for chunk in r.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            f.write(chunk)
    except Exception as exc:  # noqa: BLE001 — network errors of many shapes
        log_event(logger, "model_install_tier_failed",
                  {"task_id": task_id, "tier": "modelscope", "error": repr(exc)},
                  level=logging.WARNING)
        return
    if model_policy.is_model_in_cache(task.model_id):
        _registry.update(task_id, state="installed", percent=100)
        log_event(logger, "model_install_complete",
                  {"task_id": task_id, "tier": "modelscope", "model_id": task.model_id})


def _set_manual_required(task_id: str) -> None:
    task = _registry.get(task_id)
    if task is None:
        return
    target_dir = model_policy.hf_cache_dir_for(task.model_id) / "snapshots" / "manual"
    files = [
        {
            "name": name,
            "url": f"https://huggingface.co/{task.model_id}/resolve/main/{name}",
            "target": str(target_dir / name),
        }
        for name in model_policy.critical_files(task.model_id)
    ]
    _registry.update(
        task_id,
        state="manual_required",
        manual={"files": files, "target_dir": str(target_dir)},
    )
    log_event(logger, "model_install_manual_required",
              {"task_id": task_id, "model_id": task.model_id})
