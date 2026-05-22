"""Model preset policy + HuggingFace cache layout helpers.

Three Whisper presets (CLAUDE.md):
- FAST         -> mlx-community/whisper-small-mlx
- BALANCED     -> mlx-community/whisper-large-v3-turbo  (default; matches config.MODEL_NAME)
- MAX_QUALITY  -> mlx-community/whisper-large-v3-mlx

Cache layout matches what huggingface_hub.snapshot_download writes:
  ~/.cache/huggingface/hub/models--<org>--<name>/snapshots/<rev>/<file>
"""

from __future__ import annotations

import hashlib
from enum import Enum
from pathlib import Path

HF_HUB_CACHE = Path.home() / ".cache" / "huggingface" / "hub"


class Preset(str, Enum):
    FAST = "fast"
    BALANCED = "balanced"
    MAX_QUALITY = "max_quality"


PRESET_TO_MODEL_ID: dict[Preset, str] = {
    Preset.FAST: "mlx-community/whisper-small-mlx",
    Preset.BALANCED: "mlx-community/whisper-large-v3-turbo",
    Preset.MAX_QUALITY: "mlx-community/whisper-large-v3-mlx",
}

DEFAULT_PRESET = Preset.BALANCED

# Critical files required for mlx-whisper to load a model. Names follow the
# raw layout published by mlx-community on HuggingFace. mlx-whisper relies on
# the bundled tiktoken tokenizer, so the model repo itself does NOT ship a
# tokenizer.json — only weights and config.
_DEFAULT_CRITICAL_FILES: tuple[str, ...] = ("weights.safetensors", "config.json")


def model_id_for(preset: Preset | str) -> str:
    if isinstance(preset, str):
        preset = Preset(preset)
    return PRESET_TO_MODEL_ID[preset]


def hf_cache_dir_for(model_id: str) -> Path:
    safe = model_id.replace("/", "--")
    return HF_HUB_CACHE / f"models--{safe}"


def _resolve_snapshot_dir(model_id: str) -> Path | None:
    snapshots = hf_cache_dir_for(model_id) / "snapshots"
    if not snapshots.is_dir():
        return None
    for entry in snapshots.iterdir():
        if entry.is_dir() and any(entry.iterdir()):
            return entry
    return None


def critical_files(model_id: str) -> tuple[str, ...]:
    # Kept as a function so future per-model overrides land here.
    return _DEFAULT_CRITICAL_FILES


def is_model_in_cache(model_id: str) -> bool:
    snap = _resolve_snapshot_dir(model_id)
    if snap is None:
        return False
    for name in critical_files(model_id):
        target = snap / name
        if not target.exists():
            return False
    return True


def installed_presets() -> list[Preset]:
    return [p for p in Preset if is_model_in_cache(model_id_for(p))]


def missing_presets() -> list[Preset]:
    return [p for p in Preset if not is_model_in_cache(model_id_for(p))]


def expected_sha256(model_id: str) -> dict[str, str]:
    """Map of {filename -> sha256}. Empty for Phase 3 — populated later.

    When empty, /models/verify only checks presence.
    """
    return {}


def file_sha256(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()
