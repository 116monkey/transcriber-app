"""Smoke for backend/capture/jazz_watcher.py — JazzTriggerLogic only.

Pure state-machine cases, no HAL, no HTTP. Sample sequences mirror the
flag behaviour probed live on 2026-07-18:

    lobby      -> mic=1 sound=0
    in meeting -> mic=1 sound=1
    left/mute  -> mic=0 sound=0

Exit codes: 0 all green, 1 any failure.
"""
from __future__ import annotations

import sys
import traceback
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.capture.jazz_watcher import JazzTriggerLogic  # noqa: E402


class SmokeFail(AssertionError):
    pass


def _check(cond: bool, msg: str) -> None:
    if not cond:
        raise SmokeFail(msg)


def _run(logic: JazzTriggerLogic, samples: list[tuple[int, int]]) -> list[int]:
    """Feed samples; return indices where 'start' fired."""
    fired = []
    for i, (mic, sound) in enumerate(samples):
        if logic.feed(mic, sound) == "start":
            fired.append(i)
    return fired


def case_lobby_does_not_trigger() -> None:
    logic = JazzTriggerLogic()
    fired = _run(logic, [(1, 0)] * 30)
    _check(fired == [], f"lobby (mic only) fired at {fired}")
    _check(logic.armed, "should stay armed in lobby")


def case_meeting_triggers_once() -> None:
    logic = JazzTriggerLogic()
    # lobby, then meeting: fires on 2nd consecutive sound sample, then never
    # again while flags stay up (manual stop mid-meeting must not restart).
    samples = [(1, 0)] * 3 + [(1, 1)] * 30
    fired = _run(logic, samples)
    _check(fired == [4], f"expected single fire at index 4, got {fired}")
    _check(not logic.armed, "should be disarmed after fire")


def case_single_sound_blip_ignored() -> None:
    logic = JazzTriggerLogic()
    # One-sample sound blip (ringtone/UI sound) must not fire.
    fired = _run(logic, [(0, 0), (0, 1), (0, 0), (0, 0), (0, 0)])
    _check(fired == [], f"blip fired at {fired}")


def case_rearms_after_meeting_ends() -> None:
    logic = JazzTriggerLogic()
    meeting1 = [(1, 1)] * 5
    silence = [(0, 0)] * JazzTriggerLogic.SILENT_STREAK
    meeting2 = [(1, 1)] * 5
    fired = _run(logic, meeting1 + silence + meeting2)
    _check(len(fired) == 2, f"expected 2 fires across 2 meetings, got {fired}")


def case_short_silence_does_not_rearm() -> None:
    logic = JazzTriggerLogic()
    meeting = [(1, 1)] * 5
    # Silence shorter than SILENT_STREAK (reconnect glitch), meeting resumes.
    glitch = [(0, 0)] * (JazzTriggerLogic.SILENT_STREAK - 1)
    resumed = [(1, 1)] * 5
    fired = _run(logic, meeting + glitch + resumed)
    _check(len(fired) == 1, f"reconnect glitch caused re-fire: {fired}")


def case_mute_alone_then_speech_refires() -> None:
    # Known accepted edge: full silence (mute while alone) longer than
    # SILENT_STREAK re-arms; when sound returns a NEW recording starts.
    # This documents the behaviour rather than forbidding it.
    logic = JazzTriggerLogic()
    samples = (
        [(1, 1)] * 5
        + [(0, 0)] * (JazzTriggerLogic.SILENT_STREAK + 2)
        + [(1, 1)] * 5
    )
    fired = _run(logic, samples)
    _check(len(fired) == 2, f"expected documented re-fire, got {fired}")


def case_browser_mic_mapping() -> None:
    # Browsers run the machine on the mic flag alone via feed(0, mic):
    # fires on a mic streak, ignores lobby-analog states, re-arms only
    # after mic silence. Browser sound (music/video) never enters the
    # machine, so it can neither trigger nor block re-arming.
    logic = JazzTriggerLogic()
    call1 = [(0, 1)] * 5      # mic active (browser call)
    hangup = [(0, 0)] * JazzTriggerLogic.SILENT_STREAK
    call2 = [(0, 1)] * 5
    fired = _run(logic, call1 + hangup + call2)
    _check(len(fired) == 2, f"expected 2 fires across 2 browser calls, got {fired}")


CASES: list[tuple[str, Any]] = [
    ("lobby_no_trigger", case_lobby_does_not_trigger),
    ("meeting_triggers_once", case_meeting_triggers_once),
    ("sound_blip_ignored", case_single_sound_blip_ignored),
    ("rearm_after_meeting", case_rearms_after_meeting_ends),
    ("short_silence_no_rearm", case_short_silence_does_not_rearm),
    ("mute_alone_refire_documented", case_mute_alone_then_speech_refires),
    ("browser_mic_mapping", case_browser_mic_mapping),
]


def main() -> int:
    failures: list[tuple[str, str]] = []
    for name, fn in CASES:
        try:
            fn()
            print(f"  OK    {name}")
        except SmokeFail as exc:
            print(f"  FAIL  {name}: {exc}")
            failures.append((name, str(exc)))
        except BaseException as exc:  # noqa: BLE001
            print(f"  ERR   {name}: {exc}\n{traceback.format_exc()}")
            failures.append((name, f"{type(exc).__name__}: {exc}"))
    if failures:
        print(f"\nFAILED: {len(failures)} / {len(CASES)}")
        return 1
    print(f"\nOK: {len(CASES)} / {len(CASES)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
