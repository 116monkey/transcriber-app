"""Markdown rendering for v4 transcripts.

Per docs/architecture-v4-diarization.md "Markdown export" section, the
output is minimalist:
  - one block per segment, no document header / footer / dividers
  - "## [HH:MM:SS] <display_name>\n<text>\n\n"
  - "## [HH:MM:SS]\n<text>\n\n" when speaker is None (mono OFF)
  - single trailing "\n" at EOF (POSIX-friendly)

segment.text is rendered as-is — no .strip(). Whisper sometimes
returns leading/trailing whitespace on segments; preserving that is
intentional (it's an ASR artefact, not our normalisation concern).

Empty transcript (zero segments) renders to "" — valid edge case
(diarised mono file with one short segment dropped by leakage on
some upstream change, or transcribed silence). 500 would be wrong;
empty Markdown is empty Markdown.

Special characters inside segment.text (e.g. literal "##", "**") are
NOT escaped. A transcript is speech, not a Markdown document; users
who copy into their own .md files can post-process. Defensive escaping
would only make the file harder to read.
"""

from __future__ import annotations

from .speaker_names import get_display_name
from .transcript_schema import TranscriptDocument


def format_timestamp(seconds: float) -> str:
    """HH:MM:SS with int truncation. max(0,...) guards against any
    accidental negative input — Whisper/VAD never produce these, but
    we lose nothing by being defensive at the formatter level."""
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def render_markdown(transcript: TranscriptDocument) -> str:
    blocks: list[str] = []
    for seg in transcript.segments:
        ts = format_timestamp(seg.start)
        label = get_display_name(seg.speaker, transcript)
        header = f"## [{ts}] {label}" if label else f"## [{ts}]"
        blocks.append(f"{header}\n{seg.text}")
    if not blocks:
        return ""
    return "\n\n".join(blocks) + "\n"
