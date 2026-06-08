"""Smoke for QueueManager.cancel_awaiting(delete_source=...).

Validates the recordings/ cleanup branch added in B1 without touching
ffmpeg/mlx (use_mock_engine=True). Three cases:

  1. inputs/foo.wav, delete_source=False     -> outcome "ok", file gone
     (BYTE-FOR-BYTE preservation of pre-B1 behaviour).
  2. recordings/bar.wav:
     2a. delete_source=False                 -> "ok", file kept.
     2b. delete_source=True                  -> "ok", file gone.
  3. recordings/link.wav  ->  <outside>/target.wav  (symlink leaving
     recordings/), delete_source=True        -> "ok", target intact,
     symlink intact (guard sees resolved target outside recordings/).

Exit codes:
    0 - all green.
    1 - any assertion failure.
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import traceback
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.core import storage  # noqa: E402


@dataclass
class _Case:
    name: str
    ok: bool
    detail: str = ""


def _override_storage(root: Path) -> None:
    """Repoint module-level storage constants at a temp tree.

    Must run BEFORE QueueManager is constructed - the manager captures
    storage.get_jobs_state_path() in __init__.
    """
    storage.INPUTS_DIR = root / "inputs"
    storage.RECORDINGS_DIR = root / "recordings"
    storage.PREPROCESSED_DIR = root / "preprocessed"
    storage.TRANSCRIPTS_DIR = root / "transcripts"
    storage.JOBS_STATE_PATH = root / "jobs_state.json"
    for d in (
        storage.INPUTS_DIR,
        storage.RECORDINGS_DIR,
        storage.PREPROCESSED_DIR,
        storage.TRANSCRIPTS_DIR,
    ):
        d.mkdir(parents=True, exist_ok=True)


def _make_awaiting(mgr, *, file_path: Path, job_id: str) -> None:
    from backend.core.queue_manager import Job
    now = "2026-06-08T00:00:00.000+00:00"
    mgr._jobs[job_id] = Job(
        id=job_id,
        file_path=str(file_path),
        original_filename=file_path.name,
        language="ru",
        preset="balanced",
        state="awaiting_confirmation",
        failure_reason=None,
        created_at=now,
        updated_at=now,
    )


async def _run() -> list[_Case]:
    from backend.core.queue_manager import QueueManager

    results: list[_Case] = []
    mgr = QueueManager(use_mock_engine=True)
    await mgr.start()
    try:
        # ---- Case 1: inputs/ without flag - pre-B1 behaviour ----
        f1 = storage.INPUTS_DIR / "case1.wav"
        f1.write_bytes(b"x")
        _make_awaiting(mgr, file_path=f1, job_id="job-1")
        outcome = await mgr.cancel_awaiting("job-1")
        ok = outcome == "ok" and not f1.exists()
        results.append(_Case(
            "case1: inputs/, no flag -> file removed",
            ok,
            f"outcome={outcome!r} exists={f1.exists()}",
        ))

        # ---- Case 2a: recordings/ without flag - kept ----
        f2 = storage.RECORDINGS_DIR / "case2.wav"
        f2.write_bytes(b"x")
        _make_awaiting(mgr, file_path=f2, job_id="job-2a")
        outcome = await mgr.cancel_awaiting("job-2a")
        ok = outcome == "ok" and f2.exists()
        results.append(_Case(
            "case2a: recordings/, no flag -> file kept",
            ok,
            f"outcome={outcome!r} exists={f2.exists()}",
        ))

        # ---- Case 2b: recordings/ with flag - removed ----
        _make_awaiting(mgr, file_path=f2, job_id="job-2b")
        outcome = await mgr.cancel_awaiting("job-2b", delete_source=True)
        ok = outcome == "ok" and not f2.exists()
        results.append(_Case(
            "case2b: recordings/, delete_source=True -> file removed",
            ok,
            f"outcome={outcome!r} exists={f2.exists()}",
        ))

        # ---- Case 3: symlink in recordings/ -> outside, flag=True ----
        outside_dir = storage.RECORDINGS_DIR.parent / "outside"
        outside_dir.mkdir(parents=True, exist_ok=True)
        target = outside_dir / "target.wav"
        target.write_bytes(b"x")
        link = storage.RECORDINGS_DIR / "case3-link.wav"
        link.symlink_to(target)
        _make_awaiting(mgr, file_path=link, job_id="job-3")
        outcome = await mgr.cancel_awaiting("job-3", delete_source=True)
        ok = (
            outcome == "ok"
            and target.exists()
            and link.is_symlink()
        )
        results.append(_Case(
            "case3: recordings/symlink->outside, flag -> target & symlink both intact",
            ok,
            f"outcome={outcome!r} target={target.exists()} link={link.is_symlink()}",
        ))
    finally:
        await mgr.stop()
    return results


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="cancel-awaiting-smoke-") as tmp:
        root = Path(tmp).resolve()
        _override_storage(root)
        try:
            cases = asyncio.run(_run())
        except Exception:
            traceback.print_exc()
            return 1

    failed = 0
    for c in cases:
        tag = "PASS" if c.ok else "FAIL"
        print(f"[{tag}] {c.name}  ({c.detail})")
        if not c.ok:
            failed += 1
    print(f"\n{len(cases) - failed}/{len(cases)} green")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
