"""Live HAL+audio+mic smoke for Recorder (commit #6 — Phase 7).

OPERATIONAL REQUIREMENTS (read before running!):

  1. Screen Recording TCC must be granted to the running interpreter.
     Open System Settings → Privacy & Security → Screen Recording,
     enable for your terminal app (e.g., Ghostty), then FULLY QUIT it
     with Cmd+Q (TCC is bound on process spawn) and rerun. If TCC is
     missing the script exits 2 — that is NOT a code failure.
  2. Microphone TCC will be prompted on first stream open — click
     "Allow". If denied, MicStream.start() raises and the test fails.
  3. WEAR HEADPHONES during Test 1 (online). Otherwise the mic picks
     up afplay leaking out of the speakers, and the L-channel RMS
     check passes for the WRONG reason — you would be measuring echo,
     not your voice. The dropped_blocks=0 invariant is unaffected by
     headphones; only RMS interpretation changes.
  4. SPEAK into the mic for the windows the script announces:
       Test 1 (online):     ~4 seconds
       Test 1b (short):     no speech required (structural only)
       Test 2 (in-person):  ~1.5 seconds

Run:
    TAP_TRACE=1 .venv/bin/python scripts/smoke_recorder.py

Exit codes:
    0 — all tests passed, no HAL leak, dropped_blocks=0 everywhere,
        tap_trace.log step-event order matches canonical sequence.
    2 — Screen Recording TCC missing (NOT a code failure — fix and rerun).
    1 — real failure: dropped blocks, RMS too low, leak, crash, or
        wrong step-event order in tap_trace.log.
"""
from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

# Enable TAP_TRACE BEFORE importing anything that touches hal_trace.
# The check inside hal_trace is lazy, so post-import would also work,
# but belt-and-braces makes the smoke self-contained.
os.environ.setdefault("TAP_TRACE", "1")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.capture.aggregate_cleanup import iterate_aggregate_devices  # noqa: E402
from backend.capture.recorder import Recorder  # noqa: E402
from backend.capture.base import RecordingMode  # noqa: E402
from backend.capture.tap_manager import AGGREGATE_UID_PREFIX  # noqa: E402
from backend.core.config import TAP_TRACE_LOG_PATH  # noqa: E402


DEFAULT_AUDIO_CMD = (
    "sh -c 'while true; do "
    "afplay /System/Library/Sounds/Submarine.aiff; "
    "done'"
)

ONLINE_RECORD_SECONDS = 4.0
SHORT_RECORD_SECONDS = 1.0
INPERSON_RECORD_SECONDS = 1.5
HAL_SETTLE_SECONDS = 0.3

# RMS thresholds (int16). L-floor is generous — ambient room hum
# usually clears it even without speech.
RMS_L_FLOOR = 100.0
RMS_R_FLOOR = 500.0
RMS_MONO_FLOOR = 50.0

CANONICAL_START_EVENTS = (
    "recording_step_1_tap_setup_done",
    "recording_step_2_mic_started",
    "recording_step_3_ioproc_started",
)
CANONICAL_STOP_EVENTS = (
    "recording_stop_step_1_ioproc_stopped",
    "recording_stop_step_2_mic_stopped",
    "recording_stop_step_3_aggregate_destroyed",
)
CANONICAL_ALL_STEP_EVENTS = CANONICAL_START_EVENTS + CANONICAL_STOP_EVENTS


def print_banner(msg: str) -> None:
    print()
    print("=" * 72)
    print(msg)
    print("=" * 72)


def preflight_tcc() -> bool:
    try:
        from Quartz import CGPreflightScreenCaptureAccess  # type: ignore
    except Exception as e:
        print(f"FAIL: cannot import Quartz.CGPreflightScreenCaptureAccess: {e}")
        return False
    return bool(CGPreflightScreenCaptureAccess())


def leak_count() -> list[str]:
    return [
        a.uid for a in iterate_aggregate_devices()
        if a.uid and a.uid.startswith(AGGREGATE_UID_PREFIX)
    ]


def spawn_audio_source() -> subprocess.Popen:
    raw = os.environ.get("SMOKE_AUDIO_CMD", DEFAULT_AUDIO_CMD)
    # New process group so killing the wrapper also kills afplay children.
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


def rms_of(samples: np.ndarray) -> float:
    if samples.size == 0:
        return 0.0
    # float64 accumulator: int16**2 overflows int32 on multi-second buffers.
    return float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))


def read_wav(path: Path) -> tuple[int, int, int, np.ndarray]:
    """Return (channels, samplerate, sampwidth, samples_int16)."""
    with wave.open(str(path), "rb") as r:
        channels = r.getnchannels()
        samplerate = r.getframerate()
        sampwidth = r.getsampwidth()
        nframes = r.getnframes()
        raw = r.readframes(nframes)
    arr = np.frombuffer(raw, dtype=np.int16)
    return channels, samplerate, sampwidth, arr


def parse_tap_trace_step_events() -> list[str]:
    """Return all canonical step events from tap_trace.log in file order.

    Filter by event name only. Caller inspects the tail to verify the
    last six are in canonical order.
    """
    out: list[str] = []
    if not TAP_TRACE_LOG_PATH.exists():
        return out
    with open(TAP_TRACE_LOG_PATH, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            ev = entry.get("event")
            if ev in CANONICAL_ALL_STEP_EVENTS:
                out.append(ev)
    return out


def assert_canonical_tail(initial_count: int) -> int:
    """Assert the last six canonical step events match the expected
    order. Returns the new total count for chaining across tests, or
    -1 on failure.
    """
    events = parse_tap_trace_step_events()
    if len(events) < initial_count + 6:
        print(
            f"FAIL tap_trace.log canonical step-event count: "
            f"have {len(events)}, need at least {initial_count + 6}"
        )
        return -1
    tail = tuple(events[-6:])
    if tail != CANONICAL_ALL_STEP_EVENTS:
        print(
            "FAIL tap_trace.log step-event order at tail:\n"
            f"  got:      {list(tail)}\n"
            f"  expected: {list(CANONICAL_ALL_STEP_EVENTS)}"
        )
        return -1
    print("OK tap_trace.log step-event order: 6 events in canonical sequence")
    return len(events)


# ----- TEST 1: full online round-trip --------------------------------


def test_online() -> int:
    print_banner(
        "TEST 1: ONLINE_MEETING round-trip (~4s)\n"
        "  REQUIREMENTS:\n"
        "    - Wear headphones (otherwise mic captures afplay echo).\n"
        "    - Microphone TCC: click 'Allow' if prompted.\n"
        f"    - SPEAK into the mic for ~{ONLINE_RECORD_SECONDS:.0f} seconds.\n"
        "  afplay loop plays Submarine.aiff as the system audio source."
    )

    pre = leak_count()
    if pre:
        print(f"FAIL pre-test leftover aggregates: {pre}")
        return 1

    initial_markers = len(parse_tap_trace_step_events())

    recorder = Recorder()
    audio_proc: subprocess.Popen | None = None
    tmp = tempfile.mkdtemp(prefix="recorder_smoke_")
    out_path = Path(tmp) / "online.wav"

    try:
        audio_proc = spawn_audio_source()
        time.sleep(0.25)  # let afplay warm up

        recorder.start(out_path, RecordingMode.ONLINE_MEETING)
        print(f"OK Recorder.start(ONLINE_MEETING) -> {out_path}")

        # Live status check while recording.
        time.sleep(0.3)
        live = recorder.get_status()
        if live.state != "recording":
            print(f"FAIL live status state: {live.state!r} (expected 'recording')")
            return 1
        print(
            f"OK live status: state={live.state} "
            f"duration={live.duration_seconds:.2f}s "
            f"recording_id={live.recording_id and live.recording_id[:8]}"
        )

        print(f"  SPEAK NOW for ~{ONLINE_RECORD_SECONDS:.0f}s...")
        time.sleep(ONLINE_RECORD_SECONDS)

        # Mid-record liveness: duration must reflect elapsed wall-clock.
        mid = recorder.get_status()
        if mid.duration_seconds < ONLINE_RECORD_SECONDS - 0.5:
            print(
                f"FAIL mid-record duration: {mid.duration_seconds:.2f}s "
                f"< {ONLINE_RECORD_SECONDS - 0.5:.2f}s"
            )
            return 1
        print(f"OK mid-record liveness: duration={mid.duration_seconds:.2f}s")

        result = recorder.stop()
        print(
            f"OK Recorder.stop(): id={result.recording_id[:8]} "
            f"channels={result.channels} duration={result.duration_seconds:.2f}s"
        )
    finally:
        if audio_proc is not None:
            kill_audio_source(audio_proc)

    # Post-stop status must be idle, sample_count must reflect what
    # was written (final values are retained until next start()).
    final_status = recorder.get_status()
    if final_status.state != "idle":
        print(f"FAIL post-stop status state: {final_status.state!r}")
        return 1
    if final_status.sample_count <= 0:
        print(f"FAIL post-stop sample_count: {final_status.sample_count}")
        return 1
    print(
        f"OK post-stop state=idle sample_count={final_status.sample_count} "
        f"duration={final_status.duration_seconds:.2f}s"
    )

    # last_stats: dropped_blocks=0 in BOTH channels under joint load.
    # This is the most important assertion of the whole smoke.
    stats = recorder.last_stats()
    if stats is None:
        print("FAIL last_stats() is None after successful stop")
        return 1
    if "mic" not in stats or "aggregate" not in stats or "writer" not in stats:
        print(f"FAIL last_stats missing keys: {sorted(stats.keys())}")
        return 1
    mic_dropped = stats["mic"].get("dropped_blocks", -1)
    agg_dropped = stats["aggregate"].get("dropped_blocks", -1)
    mic_overflow = stats["mic"].get("overflow_count", -1)
    agg_excs = stats["aggregate"].get("callback_exceptions", -1)
    writer_after_close = stats["writer"].get("add_after_close_count", -1)
    consumer_timeout = stats.get("consumer_join_timeout")
    print(
        f"  mic.dropped_blocks={mic_dropped} mic.overflow_count={mic_overflow}\n"
        f"  aggregate.dropped_blocks={agg_dropped} "
        f"aggregate.callback_exceptions={agg_excs}\n"
        f"  writer.add_after_close_count={writer_after_close}\n"
        f"  consumer_join_timeout={consumer_timeout}"
    )
    if mic_dropped != 0:
        print(f"FAIL mic.dropped_blocks={mic_dropped}")
        return 1
    if agg_dropped != 0:
        print(f"FAIL aggregate.dropped_blocks={agg_dropped}")
        return 1
    if mic_overflow != 0:
        print(f"FAIL mic.overflow_count={mic_overflow}")
        return 1
    if agg_excs != 0:
        print(f"FAIL aggregate.callback_exceptions={agg_excs}")
        return 1
    if writer_after_close != 0:
        print(f"FAIL writer.add_after_close_count={writer_after_close}")
        return 1
    if consumer_timeout:
        print("FAIL consumer_join_timeout=True")
        return 1

    # WAV structural check.
    channels, samplerate, sampwidth, arr = read_wav(out_path)
    if channels != 2 or samplerate != 48000 or sampwidth != 2:
        print(
            f"FAIL WAV format: channels={channels} samplerate={samplerate} "
            f"sampwidth={sampwidth} (expected 2/48000/2)"
        )
        return 1
    frames = arr.size // 2
    duration = frames / samplerate
    print(f"OK WAV: channels=2, samplerate=48000, frames={frames}, duration={duration:.2f}s")
    if not (ONLINE_RECORD_SECONDS * 0.5 < duration < ONLINE_RECORD_SECONDS * 1.6):
        print(
            f"FAIL WAV duration {duration:.2f}s outside "
            f"[{ONLINE_RECORD_SECONDS*0.5:.2f}, {ONLINE_RECORD_SECONDS*1.6:.2f}]"
        )
        return 1

    pairs = arr.reshape(-1, 2)
    rms_l = rms_of(pairs[:, 0])
    rms_r = rms_of(pairs[:, 1])
    print(f"OK RMS: L={rms_l:.1f} (mic) R={rms_r:.1f} (system)")
    if rms_l <= RMS_L_FLOOR:
        print(f"FAIL rms_L {rms_l:.1f} <= floor {RMS_L_FLOOR}")
        return 1
    if rms_r <= RMS_R_FLOOR:
        print(f"FAIL rms_R {rms_r:.1f} <= floor {RMS_R_FLOOR}")
        return 1

    # Step-event ordering in tap_trace.log — the cheapest direct proof
    # of the start/stop ordering invariant.
    if assert_canonical_tail(initial_markers) < 0:
        return 1

    time.sleep(HAL_SETTLE_SECONDS)
    post = leak_count()
    if post:
        print(f"FAIL post-test leftover aggregates: {post}")
        return 1
    print("OK leak check (HAL): no transcriber-app-tap-* aggregates remain")
    return 0


# ----- TEST 1b: short online start -> immediate stop ------------------


def test_online_short() -> int:
    print_banner(
        f"TEST 1b: ONLINE_MEETING short start->stop (~{SHORT_RECORD_SECONDS:.1f}s)\n"
        "  Structural-only check. No mic interaction needed."
    )

    initial_markers = len(parse_tap_trace_step_events())
    recorder = Recorder()
    tmp = tempfile.mkdtemp(prefix="recorder_smoke_")
    out_path = Path(tmp) / "online_short.wav"

    recorder.start(out_path, RecordingMode.ONLINE_MEETING)
    print(f"OK Recorder.start() short -> {out_path}")
    time.sleep(SHORT_RECORD_SECONDS)
    result = recorder.stop()
    print(f"OK Recorder.stop() short: duration={result.duration_seconds:.2f}s")

    stats = recorder.last_stats()
    if stats is None:
        print("FAIL short last_stats() is None")
        return 1
    if "mic" not in stats or "aggregate" not in stats:
        print(f"FAIL short last_stats keys: {sorted(stats.keys())}")
        return 1
    if stats["mic"].get("dropped_blocks") != 0:
        print(f"FAIL short mic.dropped_blocks={stats['mic'].get('dropped_blocks')}")
        return 1
    if stats["aggregate"].get("dropped_blocks") != 0:
        print(
            f"FAIL short aggregate.dropped_blocks="
            f"{stats['aggregate'].get('dropped_blocks')}"
        )
        return 1

    channels, samplerate, sampwidth, arr = read_wav(out_path)
    if channels != 2 or samplerate != 48000 or sampwidth != 2:
        print(
            f"FAIL short WAV format: channels={channels} samplerate={samplerate} "
            f"sampwidth={sampwidth}"
        )
        return 1
    if arr.size == 0:
        print("FAIL short WAV has zero samples")
        return 1
    frames = arr.size // 2
    duration = frames / samplerate
    if not (0.3 < duration < 1.8):
        print(f"FAIL short WAV duration {duration:.2f}s outside [0.3, 1.8]")
        return 1
    print(f"OK short WAV: channels=2, frames={frames}, duration={duration:.2f}s")

    if assert_canonical_tail(initial_markers) < 0:
        return 1

    time.sleep(HAL_SETTLE_SECONDS)
    post = leak_count()
    if post:
        print(f"FAIL short post-test leftover aggregates: {post}")
        return 1
    print("OK leak check (HAL) after short test")
    return 0


# ----- TEST 2: in_person quick ----------------------------------------


def test_in_person() -> int:
    print_banner(
        f"TEST 2: IN_PERSON_MEETING (~{INPERSON_RECORD_SECONDS}s)\n"
        "  REQUIREMENTS:\n"
        f"    - SPEAK into the mic for ~{INPERSON_RECORD_SECONDS}s.\n"
        "    - No tap, no aggregate — mic only."
    )

    recorder = Recorder()
    tmp = tempfile.mkdtemp(prefix="recorder_smoke_")
    out_path = Path(tmp) / "in_person.wav"

    recorder.start(out_path, RecordingMode.IN_PERSON_MEETING)
    print(f"OK Recorder.start(IN_PERSON_MEETING) -> {out_path}")
    print(f"  SPEAK NOW for ~{INPERSON_RECORD_SECONDS}s...")
    time.sleep(INPERSON_RECORD_SECONDS)
    result = recorder.stop()
    print(f"OK Recorder.stop(): duration={result.duration_seconds:.2f}s")

    final_status = recorder.get_status()
    if final_status.state != "idle":
        print(f"FAIL post-stop state: {final_status.state!r}")
        return 1

    stats = recorder.last_stats()
    if stats is None:
        print("FAIL last_stats() is None after in_person stop")
        return 1
    if "mic" not in stats or "writer" not in stats:
        print(f"FAIL in_person last_stats missing keys: {sorted(stats.keys())}")
        return 1
    if "aggregate" in stats:
        print("FAIL in_person last_stats unexpectedly contains 'aggregate' key")
        return 1
    mic_dropped = stats["mic"].get("dropped_blocks", -1)
    mic_overflow = stats["mic"].get("overflow_count", -1)
    mic_excs = stats["mic"].get("callback_exceptions", -1)
    print(
        f"  mic.dropped_blocks={mic_dropped} "
        f"mic.overflow_count={mic_overflow} "
        f"mic.callback_exceptions={mic_excs}"
    )
    if mic_dropped != 0:
        print(f"FAIL in_person mic.dropped_blocks={mic_dropped}")
        return 1
    if mic_overflow != 0:
        print(f"FAIL in_person mic.overflow_count={mic_overflow}")
        return 1
    if mic_excs != 0:
        print(f"FAIL in_person mic.callback_exceptions={mic_excs}")
        return 1

    channels, samplerate, sampwidth, arr = read_wav(out_path)
    if channels != 1 or samplerate != 48000 or sampwidth != 2:
        print(
            f"FAIL in_person WAV format: channels={channels} "
            f"samplerate={samplerate} sampwidth={sampwidth} (expected 1/48000/2)"
        )
        return 1
    duration = arr.size / samplerate
    if not (INPERSON_RECORD_SECONDS * 0.5 < duration < INPERSON_RECORD_SECONDS * 1.6):
        print(
            f"FAIL in_person WAV duration {duration:.2f}s outside "
            f"[{INPERSON_RECORD_SECONDS*0.5:.2f}, {INPERSON_RECORD_SECONDS*1.6:.2f}]"
        )
        return 1
    rms = rms_of(arr)
    print(
        f"OK in_person WAV: channels=1, samples={arr.size}, "
        f"duration={duration:.2f}s, RMS={rms:.1f}"
    )
    if rms <= RMS_MONO_FLOOR:
        print(f"FAIL in_person RMS {rms:.1f} <= floor {RMS_MONO_FLOOR}")
        return 1
    return 0


# ----- driver --------------------------------------------------------


def main() -> int:
    print(__doc__)

    if not preflight_tcc():
        print(
            "\nSKIP: Screen Recording TCC not granted.\n"
            "  System Settings → Privacy & Security → Screen Recording,\n"
            "  enable for your terminal app, FULLY QUIT (Cmd+Q), then rerun.\n"
        )
        return 2
    print("OK Screen Recording TCC granted.")

    pre = leak_count()
    if pre:
        print(f"FAIL initial leftover aggregates: {pre}")
        return 1
    print("OK no phantom aggregates at start.")

    rc = test_online()
    if rc != 0:
        return rc

    rc = test_online_short()
    if rc != 0:
        return rc

    rc = test_in_person()
    if rc != 0:
        return rc

    time.sleep(HAL_SETTLE_SECONDS)
    final_leak = leak_count()
    if final_leak:
        print(f"FAIL final leftover aggregates: {final_leak}")
        return 1
    print("\nALL SMOKE TESTS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
