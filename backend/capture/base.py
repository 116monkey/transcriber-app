"""Capture domain types — recorder interface, mode enum, status snapshot.

Shared types consumed by:
- backend/capture/recorder.py — orchestrator implementing RecorderInterface
- backend/api/recording.py    — REST handlers reading get_status()

No CoreAudio / sounddevice imports here — pure types and dataclasses,
safe to import from anywhere without pulling HAL initialization.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Literal, Optional, Protocol


class RecordingMode(str, Enum):
    """Recording scenarios per architecture-v4. No SOLO / SYSTEM."""

    ONLINE_MEETING = "online_meeting"
    IN_PERSON_MEETING = "in_person_meeting"


RecorderState = Literal[
    "idle",
    "setting_up",
    "recording",
    "stopping",
    "failed",
]


@dataclass(frozen=True)
class RecorderStatus:
    """Snapshot of Recorder state. JSON-serializable for /recording/status."""

    state: RecorderState
    recording_id: Optional[str]
    mode: Optional[RecordingMode]
    started_at: Optional[str]       # ISO-8601 UTC, ms precision
    duration_seconds: float         # 0.0 when state == "idle"
    sample_count: int               # frames written (per channel for stereo)
    file_path: Optional[str]        # set from "setting_up" onwards
    error: Optional[str]            # set only when state == "failed"


@dataclass(frozen=True)
class RecordingResult:
    """Returned by Recorder.stop(); fed to queue_manager.submit()."""

    recording_id: str
    file_path: Path
    mode: RecordingMode
    channels: int                   # 1 (mono) or 2 (stereo dual-channel)
    sample_rate: int                # 48000
    duration_seconds: float


class RecorderInterface(Protocol):
    def get_status(self) -> RecorderStatus: ...

    def start(self, output_path: Path, mode: RecordingMode) -> None: ...

    def stop(self) -> RecordingResult: ...
