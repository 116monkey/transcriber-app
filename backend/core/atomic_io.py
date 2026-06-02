"""Atomic file write helpers.

Pattern: write to a tempfile in the target's parent directory, then
os.replace to the final name. os.replace is atomic on the same
filesystem, so readers always see either the prior or the new complete
file, never a half-written one.

Mirrors the inlined pattern previously living in api/export.py and
asr/transcript_schema.save_transcript. Callers are responsible for
ensuring path.parent exists.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def atomic_write_bytes(path: Path, data: bytes) -> int:
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise
    return len(data)


def atomic_write_text(path: Path, content: str, encoding: str = "utf-8") -> int:
    return atomic_write_bytes(path, content.encode(encoding))
