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

Hallucinated segments are excluded from the rendered Markdown (but kept
in the TranscriptDocument on disk — the JSON stays the source of truth).
Whisper, trained on subtitles, emits stock phrases on silence/noise:
"Продолжение следует...", "Субтитры сделал DimaTorzok", bare "!".
A real meeting transcript can be >50% such blocks. Matching is exact
on the normalised segment text (lowercase, collapsed whitespace,
surrounding punctuation stripped) — a phrase merely *containing*
a blocklisted string is never dropped.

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

import re

from .speaker_names import get_display_name
from .transcript_schema import TranscriptDocument

# Exact-match blocklist of known Whisper hallucinations, in normalised
# form (see _normalize). Extend as new artefacts show up in real
# transcripts; keep entries lowercase and punctuation-free.
HALLUCINATION_BLOCKLIST: frozenset[str] = frozenset(
    {
        "продолжение следует",
        "субтитры сделал dimatorzok",
        "субтитры делал dimatorzok",
        "субтитры создавал dimatorzok",
    }
)

_WS_RE = re.compile(r"\s+")
_EDGE_PUNCT_RE = re.compile(r"^\W+|\W+$", re.UNICODE)


def _normalize(text: str) -> str:
    """Lowercase, collapse inner whitespace, strip surrounding
    punctuation — so "Продолжение следует..." and " продолжение
    следует " normalise to the same key. Inner punctuation stays:
    we only ever match whole stock phrases, not fragments."""
    collapsed = _WS_RE.sub(" ", text).strip().lower()
    return _EDGE_PUNCT_RE.sub("", collapsed)


def is_hallucinated_text(text: str) -> bool:
    """True for segments that carry no speech: known Whisper stock
    phrases and punctuation-only/empty text (a bare "!" normalises
    to "")."""
    normalized = _normalize(text)
    return not normalized or normalized in HALLUCINATION_BLOCKLIST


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
        if is_hallucinated_text(seg.text):
            continue
        ts = format_timestamp(seg.start)
        label = get_display_name(seg.speaker, transcript)
        header = f"## [{ts}] {label}" if label else f"## [{ts}]"
        blocks.append(f"{header}\n{seg.text}")
    if not blocks:
        return ""
    return "\n\n".join(blocks) + "\n"
