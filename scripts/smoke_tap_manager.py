"""Live HAL round-trip smoke for TapManager.

Run manually (requires Screen Recording TCC granted to the interpreter):
    TAP_TRACE=1 .venv/bin/python scripts/smoke_tap_manager.py

NOT part of CI. Verifies that:
- setup() creates a tap + aggregate and HAL really honors the dict
  (not just status==0): reads the aggregate's DeviceUID back through
  HAL and matches it against the UID we asked for, and reads the
  aggregate's TapList back and confirms it contains our tap_uuid.
- The aggregate appears in the in-process HAL enumeration BEFORE
  teardown and is gone AFTER.
- system_profiler observation is captured for reference. Private
  aggregates are typically NOT listed by system_profiler — this is
  expected. The authoritative leak check is the HAL enumeration.

If Screen Recording TCC is not granted, setup() raises
ScreenRecordingPermissionError and the script exits cleanly with code 0
(this is a valid outcome, not a code bug).
"""
from __future__ import annotations

import struct
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import CoreAudio  # type: ignore  # noqa: E402
import objc  # noqa: E402

from backend.capture.aggregate_cleanup import iterate_aggregate_devices  # noqa: E402
from backend.capture.tap_manager import (  # noqa: E402
    AGGREGATE_UID_PREFIX,
    ScreenRecordingPermissionError,
    TapError,
    TapManager,
    _get_property_data,
)


def find_aggregate_uid_in_hal(aggregate_id: int) -> str | None:
    for agg in iterate_aggregate_devices():
        if agg.device_id == aggregate_id:
            return agg.uid
    return None


def read_tap_list_uuids(aggregate_id: int) -> list[str]:
    """Read kAudioAggregateDevicePropertyTapList and return sub-tap UUIDs.

    pyobjc 12.1 returns a raw 8-byte CFArrayRef pointer; bridge via
    objc.objc_object so we get a real NSArray. Empirically (probed
    on macOS 26.4.1 / pyobjc 12.1), HAL flattens the TapList result:
    the array items are NSCFString UUIDs directly, NOT dicts with
    kAudioSubTapUIDKey. So `arr.objectAtIndex_(i)` is the UUID string.
    """
    raw = _get_property_data(
        aggregate_id,
        CoreAudio.kAudioAggregateDevicePropertyTapList,
        8,  # CFArrayRef is a single pointer; HAL ignores size here.
    )
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        raise RuntimeError(
            f"unexpected tap-list payload type: {type(raw).__name__}"
        )
    b = bytes(raw)
    if len(b) < 8:
        raise RuntimeError(f"tap-list buffer too short: {len(b)}")
    ptr = struct.unpack("<Q", b[:8])[0]
    if ptr == 0:
        return []
    arr = objc.objc_object(c_void_p=ptr)
    if not hasattr(arr, "count") or not hasattr(arr, "objectAtIndex_"):
        raise RuntimeError(
            f"tap-list pointer did not bridge to an NSArray-like object: "
            f"class={arr.className() if hasattr(arr, 'className') else type(arr).__name__}"
        )
    return [str(arr.objectAtIndex_(i)) for i in range(arr.count())]


def system_profiler_grep() -> str:
    try:
        proc = subprocess.run(
            ["system_profiler", "SPAudioDataType"],
            capture_output=True,
            text=True,
            timeout=15.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return f"<system_profiler failed: {e!r}>"
    matches = [
        line.strip()
        for line in (proc.stdout or "").splitlines()
        if AGGREGATE_UID_PREFIX in line
        or "TranscriberApp" in line
        or "TranscriberAppTap" in line
    ]
    return "\n".join(matches) if matches else "<no transcriber-app-tap-* lines>"


def main() -> int:
    m = TapManager()
    try:
        res = m.setup()
    except ScreenRecordingPermissionError as e:
        print(
            "EXPECTED-IF-TCC-MISSING: "
            f"ScreenRecordingPermissionError: {e} (raw_status={e.raw_status})"
        )
        print("Grant Screen Recording to the Python interpreter and re-run.")
        return 0
    except TapError as e:
        print(f"FAIL setup TapError: {e} (raw_status={e.raw_status})")
        return 1

    print(
        f"OK setup: tap_id={res.tap_id}, aggregate_id={res.aggregate_id}\n"
        f"  aggregate_uid     = {res.aggregate_uid}\n"
        f"  tap_uuid          = {res.tap_uuid}\n"
        f"  main_subdevice_uid= {res.main_subdevice_uid}"
    )

    # --- A. HAL readback: aggregate UID must match what we passed in. ---
    hal_uid = find_aggregate_uid_in_hal(res.aggregate_id)
    if hal_uid is None:
        print(
            f"FAIL readback: aggregate_id={res.aggregate_id} not in HAL "
            "enumeration after setup"
        )
        m.teardown()
        return 1
    if hal_uid != res.aggregate_uid:
        print(
            "FAIL readback: HAL reports a DIFFERENT UID for our aggregate — "
            f"dict did not land as expected\n"
            f"  asked:    {res.aggregate_uid}\n"
            f"  HAL says: {hal_uid}"
        )
        m.teardown()
        return 1
    print(f"OK readback A: aggregate UID matches ({hal_uid})")

    # --- B. HAL readback: TapList must contain our tap_uuid (real parse). ---
    # This is the gate that distinguishes "aggregate created with our name"
    # from "tap actually bound to aggregate". Wrong binding => status==0 but
    # the R channel records pure silence.
    try:
        tap_uuids = read_tap_list_uuids(res.aggregate_id)
    except TapError as e:
        print(
            "FAIL readback: AudioObjectGetPropertyData(kAudioAggregateDevicePropertyTapList) "
            f"raised TapError: {e} (raw_status={e.raw_status})"
        )
        m.teardown()
        return 1
    except RuntimeError as e:
        print(f"FAIL readback: tap-list parse failed: {e}")
        m.teardown()
        return 1
    if res.tap_uuid not in tap_uuids:
        print(
            "FAIL readback: TapList does NOT contain tap_uuid — aggregate "
            "created EMPTY (system audio would record as silence).\n"
            f"  tap_uuid:  {res.tap_uuid}\n"
            f"  tap_uuids: {tap_uuids}"
        )
        m.teardown()
        return 1
    print(
        f"OK readback B: TapList contains tap_uuid "
        f"(count={len(tap_uuids)}, uuids={tap_uuids})"
    )

    # --- C. system_profiler observation (informational, may be empty for private). ---
    print("--- system_profiler BEFORE teardown ---")
    print(system_profiler_grep())

    m.teardown()
    print("OK teardown")

    # --- D. HAL enumeration AFTER teardown — aggregate must be gone. ---
    # HAL device-list refreshes ~200-300ms after AudioHardwareDestroyAggregateDevice
    # (pyobjc 12.1 quirk documented in commit 0e69400). Settle.
    time.sleep(0.3)
    leftover = [
        a for a in iterate_aggregate_devices()
        if a.uid and a.uid.startswith(AGGREGATE_UID_PREFIX)
    ]
    if leftover:
        print(
            "FAIL leak check (HAL): aggregates with our prefix remain after teardown:\n"
            + "\n".join(f"  device_id={a.device_id} uid={a.uid}" for a in leftover)
        )
        return 1
    print("OK leak check (HAL): no transcriber-app-tap-* aggregates remain")

    # --- E. system_profiler AFTER teardown (informational). ---
    print("--- system_profiler AFTER teardown ---")
    print(system_profiler_grep())

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
