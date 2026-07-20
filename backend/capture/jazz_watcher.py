"""JazzMeetingWatcher — auto-start recording when a SaluteJazz meeting begins.

Polls the CoreAudio process object list (kAudioHardwarePropertyProcessObjectList)
once per second and aggregates the per-process IsRunningInput / IsRunningOutput
flags per watched bundle-id prefix. Two kinds of sources are watched:

1. The Jazz desktop app (JAZZ_BUNDLE_PREFIX; meeting audio lives in its
   "salutejazz.jazz-app.helper" child, so a prefix match is required).
   Observed flag behaviour (live-probed 2026-07-18 on the user's machine):
       lobby / device preview   -> mic=1 sound=0
       in meeting               -> mic=1 sound=1
       mute while alone / left  -> mic=0 sound=0
   Trigger: `sound` held for SOUND_ON_STREAK samples (lobby does not fire).

2. Browsers (BROWSER_TARGETS: Yandex Browser, Comet). A browser's sound
   flag is meaningless (music/video play constantly), so the trigger is the
   browser's MIC flag instead — and because CoreAudio cannot say which site
   opened the mic, a fired trigger is confirmed by asking the browser for
   its tab URLs via AppleScript (osascript) and looking for a Jazz tab
   (JAZZ_TAB_MARKERS). Mic without a Jazz tab = some other web call; no
   recording. First AppleScript use triggers a one-time macOS Automation
   consent prompt per browser. The browser is guaranteed to be running when
   we query it (its audio process just went active), so osascript can never
   accidentally launch it.

Auto-START only; stop is always manual (product decision). After a trigger
the source is disarmed until its signal is fully silent for SILENT_STREAK
samples, then re-arms for the next meeting. This is what prevents an
immediate restart after the user manually stops the recording mid-meeting.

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
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Literal

import CoreAudio

from ..core import app_settings
from ..core.logging_setup import get_logger, log_event
from .aggregate_cleanup import _as_str, _get_property_data, _get_property_size

logger = get_logger("capture.jazz_watcher")

JAZZ_BUNDLE_PREFIX = "salutejazz.jazz-app"

# Substrings that mark a browser tab as a Jazz meeting page.
JAZZ_TAB_MARKERS = ("jazz.sber.ru",)


@dataclass(frozen=True)
class BrowserTarget:
    label: str             # short name for logs
    bundle_prefix: str     # CoreAudio process bundle id prefix
    applescript_name: str  # name osascript addresses the app by


# Both are Chromium-based and share Chrome's AppleScript dictionary
# (NSAppleScriptEnabled verified in their Info.plists, 2026-07-19).
BROWSER_TARGETS: tuple[BrowserTarget, ...] = (
    BrowserTarget("yandex", "ru.yandex.desktop.yandex-browser", "Yandex"),
    BrowserTarget("comet", "ai.perplexity.comet", "Comet"),
)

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


def sample_audio_flags(
    prefixes: tuple[str, ...],
) -> dict[str, tuple[int, int]]:
    """One enumeration pass; aggregated (mic, sound) per bundle-id prefix.

    Sync HAL calls — run via asyncio.to_thread from the event loop.
    """
    size = _get_property_size(_SYSTEM_OBJECT, _SEL_PROCESS_OBJECT_LIST)
    data = _get_property_data(_SYSTEM_OBJECT, _SEL_PROCESS_OBJECT_LIST, size)
    if isinstance(data, (bytes, bytearray)):
        object_ids = list(struct.unpack(f"<{size // 4}I", bytes(data)))
    else:
        object_ids = [int(x) for x in data]

    flags: dict[str, list[int]] = {p: [0, 0] for p in prefixes}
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
        if not bundle:
            continue
        for prefix in prefixes:
            if bundle.startswith(prefix):
                pair = flags[prefix]
                pair[0] |= _u32_flag(object_id, _SEL_PROCESS_IS_RUNNING_INPUT)
                pair[1] |= _u32_flag(object_id, _SEL_PROCESS_IS_RUNNING_OUTPUT)
    return {p: (v[0], v[1]) for p, v in flags.items()}


def browser_has_jazz_tab(target: BrowserTarget) -> tuple[bool | None, str]:
    """Ask the browser for its tab URLs; look for a Jazz meeting tab.

    Returns (found, error). found is None when the query itself failed
    (Automation permission denied, dictionary mismatch, timeout) — callers
    must treat that as "unknown", not as "no tab". Blocking; run via
    asyncio.to_thread. Only call for a browser whose audio process is
    live, so osascript cannot launch it as a side effect.
    """
    script = (
        f'tell application "{target.applescript_name}" '
        "to get URL of tabs of every window"
    )
    try:
        proc = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, repr(exc)
    if proc.returncode != 0:
        return None, (proc.stderr or "").strip()[-300:]
    found = any(marker in proc.stdout for marker in JAZZ_TAB_MARKERS)
    return found, ""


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
        self._app_logic = JazzTriggerLogic()
        self._browser_logics: dict[str, JazzTriggerLogic] = {
            t.bundle_prefix: JazzTriggerLogic() for t in BROWSER_TARGETS
        }
        self._prefixes: tuple[str, ...] = (JAZZ_BUNDLE_PREFIX,) + tuple(
            t.bundle_prefix for t in BROWSER_TARGETS
        )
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
                    flags = await asyncio.to_thread(
                        sample_audio_flags, self._prefixes
                    )
                    consecutive_errors = 0
                    mic, sound = flags[JAZZ_BUNDLE_PREFIX]
                    if self._app_logic.feed(mic, sound) == "start":
                        await self._autostart("app")
                    for target in BROWSER_TARGETS:
                        b_mic, _ = flags[target.bundle_prefix]
                        # Browser sound is meaningless (music/video), so the
                        # machine runs on the mic flag alone: feed(0, b_mic)
                        # fires on a mic streak and re-arms on mic silence.
                        logic = self._browser_logics[target.bundle_prefix]
                        if logic.feed(0, b_mic) == "start":
                            await self._browser_trigger(target)
                # Disabled: freeze the state machines as-is. Flipping the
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

    async def _browser_trigger(self, target: BrowserTarget) -> None:
        """Browser mic went active — confirm it's a Jazz tab, then start.

        One retry after a short delay covers the "meeting page still
        loading when the mic came up" race.
        """
        for attempt in (1, 2):
            found, err = await asyncio.to_thread(browser_has_jazz_tab, target)
            if found is None:
                log_event(
                    logger,
                    "jazz_browser_tab_check_failed",
                    {"browser": target.label, "error": err},
                    level=logging.WARNING,
                )
                return
            if found:
                await self._autostart(f"browser:{target.label}")
                return
            if attempt == 1:
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=5.0)
                    return  # shutting down
                except asyncio.TimeoutError:
                    pass
        log_event(
            logger,
            "jazz_browser_mic_without_jazz_tab",
            {"browser": target.label},
        )

    async def _autostart(self, source: str) -> None:
        log_event(logger, "jazz_meeting_detected", {"source": source})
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
