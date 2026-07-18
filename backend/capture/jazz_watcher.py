"""JazzMeetingWatcher — auto-start recording when a SaluteJazz meeting begins.

Polls the CoreAudio process object list (kAudioHardwarePropertyProcessObjectList)
once per second and aggregates the per-process IsRunningInput / IsRunningOutput
flags over every process whose bundle id starts with JAZZ_BUNDLE_PREFIX (the
desktop app plays meeting audio from its "salutejazz.jazz-app.helper" child,
so a prefix match is required — the parent bundle never opens audio).

Observed flag behaviour (live-probed 2026-07-18 on the user's machine):
    lobby / device preview   -> mic=1 sound=0
    in meeting               -> mic=1 sound=1
    mute while alone / left  -> mic=0 sound=0

Trigger policy (auto-START only; stop is always manual, per product decision):
    - Start when `sound` is 1 for SOUND_ON_STREAK consecutive samples.
      The mic-only lobby state deliberately does NOT trigger.
    - After a trigger, disarm until FULL silence (mic=0 AND sound=0) holds for
      SILENT_STREAK consecutive samples, then re-arm for the next meeting.
      This is what prevents an immediate restart after the user manually
      stops the recording mid-meeting: the flags are still up, so no new
      rising edge can occur until the meeting actually ends.

The recording itself is started by POSTing to our own REST endpoint on
127.0.0.1 — the same integration surface the Electron tray uses — so the
carefully ordered start sequence and the recording_active flag-ownership
logic in api/recording.py stay single-sourced. A 409 recorder_not_idle
answer (user already recording) is treated as success: we disarm and wait
for the meeting to end.
"""

from __future__ import annotations

import asyncio
import json
import struct
import logging
import urllib.error
import urllib.request
from typing import Literal

import CoreAudio

from ..core import app_settings
from ..core.logging_setup import get_logger, log_event
from .aggregate_cleanup import _as_str, _get_property_data, _get_property_size

logger = get_logger("capture.jazz_watcher")

JAZZ_BUNDLE_PREFIX = "salutejazz.jazz-app"

_SYSTEM_OBJECT = getattr(CoreAudio, "kAudioObjectSystemObject", 1)


def _fourcc(code: str) -> int:
    return struct.unpack(">I", code.encode("ascii"))[0]


# AudioHardware.h selectors, absent from pyobjc's CoreAudio constants.
_SEL_PROCESS_OBJECT_LIST = _fourcc("prs#")  # kAudioHardwarePropertyProcessObjectList
_SEL_PROCESS_BUNDLE_ID = _fourcc("pbid")    # kAudioProcessPropertyBundleID
_SEL_PROCESS_IS_RUNNING_INPUT = _fourcc("piri")   # kAudioProcessPropertyIsRunningInput
_SEL_PROCESS_IS_RUNNING_OUTPUT = _fourcc("piro")  # kAudioProcessPropertyIsRunningOutput


def _u32_flag(object_id: int, selector: int) -> int:
    try:
        data = _get_property_data(object_id, selector, 4)
        raw = (
            bytes(data)
            if isinstance(data, (bytes, bytearray))
            else struct.pack("<I", int(data))
        )
        return struct.unpack("<I", raw[:4])[0]
    except Exception:
        # Process objects die racily between list fetch and property read.
        return 0


def sample_jazz_audio_flags() -> tuple[int, int]:
    """Return aggregated (mic_active, sound_active) over all Jazz processes.

    Sync HAL calls — run via asyncio.to_thread from the event loop.
    """
    size = _get_property_size(_SYSTEM_OBJECT, _SEL_PROCESS_OBJECT_LIST)
    data = _get_property_data(_SYSTEM_OBJECT, _SEL_PROCESS_OBJECT_LIST, size)
    if isinstance(data, (bytes, bytearray)):
        object_ids = list(struct.unpack(f"<{size // 4}I", bytes(data)))
    else:
        object_ids = [int(x) for x in data]

    mic = sound = 0
    for object_id in object_ids:
        try:
            bundle = _as_str(
                _get_property_data(
                    object_id,
                    _SEL_PROCESS_BUNDLE_ID,
                    _get_property_size(object_id, _SEL_PROCESS_BUNDLE_ID),
                )
            )
        except Exception:
            continue
        if not bundle or not bundle.startswith(JAZZ_BUNDLE_PREFIX):
            continue
        mic |= _u32_flag(object_id, _SEL_PROCESS_IS_RUNNING_INPUT)
        sound |= _u32_flag(object_id, _SEL_PROCESS_IS_RUNNING_OUTPUT)
        if mic and sound:
            break
    return mic, sound


class JazzTriggerLogic:
    """Pure edge-trigger state machine over (mic, sound) samples.

    Kept HAL-free so scripts/smoke_jazz_watcher.py can drive it directly.
    """

    SOUND_ON_STREAK = 2   # consecutive sound=1 samples to fire (debounce)
    SILENT_STREAK = 3     # consecutive fully-silent samples to re-arm

    def __init__(self) -> None:
        self._armed = True
        self._sound_streak = 0
        self._silent_streak = 0

    @property
    def armed(self) -> bool:
        return self._armed

    def feed(self, mic: int, sound: int) -> Literal["start"] | None:
        if self._armed:
            self._sound_streak = self._sound_streak + 1 if sound else 0
            if self._sound_streak >= self.SOUND_ON_STREAK:
                self._armed = False
                self._sound_streak = 0
                self._silent_streak = 0
                return "start"
            return None
        self._silent_streak = self._silent_streak + 1 if not (mic or sound) else 0
        if self._silent_streak >= self.SILENT_STREAK:
            self._armed = True
            self._sound_streak = 0
            self._silent_streak = 0
        return None


def _post_recording_start(base_url: str) -> tuple[int, str]:
    """POST /recording/start (blocking; run via to_thread). Returns (status, body)."""
    req = urllib.request.Request(
        f"{base_url}/recording/start",
        data=json.dumps({"mode": "online_meeting"}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30.0) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


class JazzMeetingWatcher:
    POLL_INTERVAL_S = 1.0
    ERROR_BACKOFF_S = 10.0

    def __init__(self, base_url: str = "http://127.0.0.1:8765") -> None:
        self._base_url = base_url
        self._logic = JazzTriggerLogic()
        self._task: asyncio.Task | None = None
        self._stop_event = asyncio.Event()

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._loop(), name="jazz_meeting_watcher")
        log_event(logger, "jazz_watcher_started", {"bundle": JAZZ_BUNDLE_PREFIX})

    async def stop(self) -> None:
        if self._task is None:
            return
        self._stop_event.set()
        try:
            await asyncio.wait_for(self._task, timeout=5.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            self._task.cancel()
        self._task = None
        log_event(logger, "jazz_watcher_stopped", {})

    async def _loop(self) -> None:
        consecutive_errors = 0
        while not self._stop_event.is_set():
            delay = self.POLL_INTERVAL_S
            try:
                settings = app_settings.get_current()
                enabled = settings is None or settings.jazz_autorecord_enabled
                if enabled:
                    mic, sound = await asyncio.to_thread(sample_jazz_audio_flags)
                    consecutive_errors = 0
                    if self._logic.feed(mic, sound) == "start":
                        await self._autostart()
                # Disabled: freeze the state machine as-is. Flipping the
                # toggle mid-meeting must not fire on a stale streak.
            except Exception as exc:
                consecutive_errors += 1
                delay = self.ERROR_BACKOFF_S
                if consecutive_errors <= 3:
                    log_event(
                        logger,
                        "jazz_watcher_sample_error",
                        {"error": repr(exc), "consecutive": consecutive_errors},
                        level=logging.WARNING,
                    )
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    async def _autostart(self) -> None:
        log_event(logger, "jazz_meeting_detected", {})
        status, body = await asyncio.to_thread(_post_recording_start, self._base_url)
        if status == 200:
            log_event(logger, "jazz_autostart_ok", {"response": body[:300]})
        elif status == 409:
            # recorder_not_idle — a recording is already running (user
            # started one manually). The meeting is covered; stay disarmed
            # until it ends.
            log_event(logger, "jazz_autostart_already_recording", {})
        else:
            log_event(
                logger,
                "jazz_autostart_failed",
                {"status": status, "response": body[:300]},
                level=logging.WARNING,
            )
