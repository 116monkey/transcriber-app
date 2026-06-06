"""Live HAL+audio smoke for AggregateCapture (commit #4).

Requires Screen Recording TCC granted to the running interpreter.
Without it, Apple's Process Tap returns noErr but delivers a
zero-only stream — caught by the RMS assertion below.

This is the FIRST smoke that needs real audio. Strategy:
1. Set up tap+aggregate via TapManager (#3).
2. Start AggregateCapture, let IOProc spin briefly.
3. Drain ~0.5 s as BASELINE (no audio source).
4. Spawn afplay (default override-able via SMOKE_AUDIO_CMD).
5. Drain ~3.0 s as SIGNAL.
6. Compute RMS for each window.
   - Require signal_rms > max(500, baseline_rms * 10).
   - If baseline_rms > 200: warn about pre-existing system audio
     contaminating the comparison (still assert if signal passes).
7. Stop everything, 300 ms HAL settle, verify no aggregate leak.

Exit codes:
    0 — RMS assertion passed, leak-free.
    2 — Screen Recording TCC not granted (informational, valid result;
        means the user must grant + restart Ghostty/Terminal and rerun).
    1 — real failure: assertion missed, leak found, or unexpected error.

Run:
    TAP_TRACE=1 .venv/bin/python scripts/smoke_aggregate_capture.py
"""
from __future__ import annotations

import os
import queue
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.capture.aggregate_cleanup import iterate_aggregate_devices  # noqa: E402
from backend.capture.coreaudio_ioproc import (  # noqa: E402
    AggregateCapture,
    AggregateCaptureError,
)
from backend.capture.tap_manager import (  # noqa: E402
    AGGREGATE_UID_PREFIX,
    ScreenRecordingPermissionError,
    TapError,
    TapManager,
)

DEFAULT_AUDIO_CMD = (
    "sh -c 'while true; do "
    "afplay /System/Library/Sounds/Submarine.aiff; "
    "done'"
)

BASELINE_TARGET_SECONDS = 0.5
SIGNAL_TARGET_SECONDS = 3.0
HAL_SETTLE_SECONDS = 0.3
RMS_MIN = 500.0        # int16 RMS floor: ≈ -36 dBFS
RMS_RATIO = 10.0       # signal must beat baseline by at least 10x
BASELINE_NOISE_WARN = 200.0  # int16 RMS — warn but don't fail


def preflight_tcc() -> bool:
    """True iff Screen Recording is already granted to this process."""
    try:
        from Quartz import CGPreflightScreenCaptureAccess  # type: ignore
    except Exception as e:
        print(f"FAIL: cannot import Quartz.CGPreflightScreenCaptureAccess: {e}")
        return False
    return bool(CGPreflightScreenCaptureAccess())


def drain_queue_for(
    q: "queue.Queue[np.ndarray]", target_seconds: float
) -> tuple[list[np.ndarray], float]:
    """Drain blocks for ~target_seconds, return (chunks, actual_elapsed)."""
    chunks: list[np.ndarray] = []
    started = time.monotonic()
    deadline = started + target_seconds
    while time.monotonic() < deadline:
        try:
            chunks.append(q.get(timeout=0.05))
        except queue.Empty:
            pass
    # Drain anything that arrived in the last poll window.
    while True:
        try:
            chunks.append(q.get_nowait())
        except queue.Empty:
            break
    return chunks, time.monotonic() - started


def rms_of(chunks: list[np.ndarray]) -> float:
    if not chunks:
        return 0.0
    samples = np.concatenate(chunks).astype(np.float64)
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(samples ** 2)))


def spawn_audio_source() -> subprocess.Popen:
    raw = os.environ.get("SMOKE_AUDIO_CMD", DEFAULT_AUDIO_CMD)
    # Use a new process group so we can clean up afplay children when
    # we kill the wrapper shell (Popen.terminate() targets only the pid).
    return subprocess.Popen(
        shlex.split(raw),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        preexec_fn=os.setsid,
    )


def kill_audio_source(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=2.0)


def leak_count() -> list[str]:
    return [
        a.uid for a in iterate_aggregate_devices()
        if a.uid and a.uid.startswith(AGGREGATE_UID_PREFIX)
    ]


def main() -> int:
    # --- 1. TCC preflight ---------------------------------------------
    if not preflight_tcc():
        print(
            "EXPECTED-IF-TCC-MISSING: Screen Recording permission not granted.\n"
            "  System Settings → Privacy & Security → Screen Recording →\n"
            "  enable for the terminal app, then FULLY QUIT Ghostty/Terminal\n"
            "  (TCC is bound on process spawn) and rerun."
        )
        return 2

    # --- 2. Leak check BEFORE -----------------------------------------
    pre = leak_count()
    if pre:
        print(f"FAIL pre-setup leftover aggregates: {pre}")
        return 1

    tap = TapManager()
    capture = AggregateCapture()
    audio_proc: subprocess.Popen | None = None

    try:
        # --- 3. tap_manager.setup() ----------------------------------
        try:
            res = tap.setup()
        except ScreenRecordingPermissionError as e:
            # CGPreflight said True a moment ago — anomaly, distinct
            # from the "no TCC at all" path so the operator can spot it.
            print(
                "ANOMALY (preflight passed but HAL denied — TCC revoked mid-run?): "
                f"ScreenRecordingPermissionError from tap.setup(): {e} "
                f"(raw_status={e.raw_status})"
            )
            return 2
        except TapError as e:
            print(f"FAIL tap.setup(): {e} (raw_status={e.raw_status})")
            return 1

        print(
            f"OK tap.setup(): aggregate_id={res.aggregate_id} "
            f"tap_uuid={res.tap_uuid}"
        )

        # --- 4. AggregateCapture.start() -----------------------------
        try:
            capture.start(res.aggregate_id)
        except AggregateCaptureError as e:
            print(
                f"FAIL AggregateCapture.start(): {e} (raw_status={e.raw_status})"
            )
            return 1
        print("OK AggregateCapture.start()")

        q = capture.get_queue()

        # --- 5. Drain BASELINE (no audio source) ---------------------
        # Allow IOProc to spin up before measuring.
        time.sleep(0.2)
        baseline_chunks, baseline_elapsed = drain_queue_for(
            q, BASELINE_TARGET_SECONDS
        )
        baseline_rms = rms_of(baseline_chunks)
        baseline_samples = sum(c.size for c in baseline_chunks)
        print(
            f"BASELINE ({BASELINE_TARGET_SECONDS}s window): drained "
            f"{baseline_samples} samples in {baseline_elapsed:.2f}s, "
            f"RMS={baseline_rms:.1f}"
        )

        # --- 6. Spawn audio source + SIGNAL drain --------------------
        audio_proc = spawn_audio_source()
        time.sleep(0.25)  # let afplay warm up
        signal_chunks, signal_elapsed = drain_queue_for(
            q, SIGNAL_TARGET_SECONDS
        )
        signal_rms = rms_of(signal_chunks)
        signal_samples = sum(c.size for c in signal_chunks)
        print(
            f"SIGNAL ({SIGNAL_TARGET_SECONDS}s window):   drained "
            f"{signal_samples} samples in {signal_elapsed:.2f}s, "
            f"RMS={signal_rms:.1f}"
        )

        # --- 7. Compute threshold and verdict ------------------------
        threshold = max(RMS_MIN, baseline_rms * RMS_RATIO)
        print(
            f"THRESHOLD: max({RMS_MIN}, baseline*{RMS_RATIO}) = {threshold:.1f}"
        )

        if baseline_rms > BASELINE_NOISE_WARN:
            print(
                f"WARN: baseline RMS {baseline_rms:.1f} > "
                f"{BASELINE_NOISE_WARN} — pre-existing system audio may be "
                "leaking into the tap. Threshold scaled accordingly."
            )

        if signal_rms <= threshold:
            print(
                f"FAIL: signal_rms={signal_rms:.1f} did not exceed "
                f"threshold={threshold:.1f}"
            )
            print(f"  capture.stats() = {capture.stats()}")
            return 1

        print(f"OK RMS assertion: {signal_rms:.1f} > {threshold:.1f}")

    finally:
        if audio_proc is not None:
            kill_audio_source(audio_proc)
        try:
            capture.stop()
            print("OK AggregateCapture.stop()")
        except Exception as e:
            print(f"WARN AggregateCapture.stop() raised: {e!r}")
        try:
            tap.teardown()
            print("OK tap.teardown()")
        except Exception as e:
            print(f"WARN tap.teardown() raised: {e!r}")

    # --- 8. Stats + leak check AFTER ----------------------------------
    print(f"capture.stats() final: {capture.stats()}")
    time.sleep(HAL_SETTLE_SECONDS)
    post = leak_count()
    if post:
        print(f"FAIL post-teardown leftover aggregates: {post}")
        return 1
    print("OK leak check (HAL): no transcriber-app-tap-* aggregates remain")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
