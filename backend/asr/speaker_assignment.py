"""Speaker assignment + two-stage leakage filter.

Per docs/architecture-v4-diarization.md, this module is the single
place where:
  - raw Whisper output (TranscribedSegment per channel) becomes
    labelled v2 Segments
  - diarization clusters become stable speaker_N / local_N / remote_N
    labels, reindexed by timeline (first cluster seen -> 1)
  - the two-stage leakage filter (text dedup + RMS energy) drops
    L-channel segments that are just acoustic echo of R via the
    speakers — covers the "no headphones" online case

Dispatcher picks one of five branches off ProcessingContext:
  (scenario, diarization_enabled, user_was_not_alone_in_room)

queue_manager handles all I/O before and after; this module is pure
computation given pre-loaded segments and per-segment cluster ids.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..core.logging_setup import get_logger, log_event
from .diarization import SpeakerSegment
from .mlx_engine import TranscribedSegment
from .rms import compute_rms_for_segments
from .transcript_schema import Segment

logger = get_logger("asr.speaker_assignment")

Scenario = Literal["online", "in_person", "uploaded_mono", "uploaded_stereo"]
SpeakerPrefix = Literal["speaker", "local", "remote"]

# Cyrillic-aware token splitter: lowercase first, then split on any run of
# characters that aren't ASCII-alphanumeric, lowercase-Cyrillic, or "ё".
# Underscore is intentionally a separator (unlike \w).
_TOKEN_RE = re.compile(r"[^a-z0-9а-яё]+")


def _norm_tokens(text: str) -> set[str]:
    return {tok for tok in _TOKEN_RE.split(text.lower()) if tok}


class SpeakerAssignmentError(Exception):
    """Raised when post-processing can't recover from malformed input.

    Kept as the contract with queue_manager, which maps it to a job
    failure with failure_reason="post_processing". The empty
    cluster_per_segment case no longer raises — it degrades to a
    single {prefix}_1 speaker (see _assign_segment_speakers).
    """


@dataclass(frozen=True)
class ProcessingContext:
    scenario: Scenario
    diarization_enabled: bool
    n_speakers_hint: int | None
    user_was_not_alone_in_room: bool

    left_audio_path: Path | None
    right_audio_path: Path | None
    mono_audio_path: Path | None

    left_segments: list[TranscribedSegment] | None
    right_segments: list[TranscribedSegment] | None
    mono_segments: list[TranscribedSegment] | None

    left_speakers: list[SpeakerSegment] | None
    right_speakers: list[SpeakerSegment] | None
    mono_speakers: list[SpeakerSegment] | None


@dataclass(frozen=True)
class AssignmentResult:
    segments: list[Segment]
    leakage_filter_applied: bool
    n_speakers_in_l: int
    n_speakers_in_r: int
    n_speakers_in_mono: int
    l_dropped_by_leakage: int


def _count_distinct_speakers(segments: list[Segment]) -> int:
    return len({s.speaker for s in segments if s.speaker is not None})


class SpeakerAssignmentProcessor:
    # Leakage filter knobs (v3 architecture, kept verbatim in v4):
    DT = 0.4                  # text-dedup window, seconds (±)
    K_RATIO = 0.25            # mic_rms < K * sys_rms -> suspect
    SILENCE_THRESHOLD = 0.04  # below this, sys is silent -> RMS check skipped

    # ---- public ----

    def process(
        self,
        ctx: ProcessingContext,
        *,
        job_id: str | None = None,
    ) -> AssignmentResult:
        started = time.monotonic()
        is_stereo = ctx.scenario in ("online", "uploaded_stereo")
        if is_stereo:
            if not ctx.diarization_enabled:
                result = self._stereo_off(ctx)
            elif ctx.user_was_not_alone_in_room:
                result = self._stereo_on_not_alone(ctx)
            else:
                result = self._stereo_on_alone(ctx)
        else:
            if ctx.diarization_enabled:
                result = self._mono_on(ctx)
            else:
                result = self._mono_off(ctx)
        self._log(job_id, ctx, result, elapsed=time.monotonic() - started)
        return result

    # ---- branch 1: stereo, diarization OFF ----

    def _stereo_off(self, ctx: ProcessingContext) -> AssignmentResult:
        l_segs = ctx.left_segments or []
        r_segs = ctx.right_segments or []
        l = [
            Segment(id=i, start=t.start, end=t.end, speaker="you", text=t.text)
            for i, t in enumerate(l_segs)
        ]
        r = [
            Segment(id=i, start=t.start, end=t.end, speaker="remote", text=t.text)
            for i, t in enumerate(r_segs)
        ]
        l_kept, l_dropped = self._apply_leakage(l, r, ctx)
        merged = self._merge_and_reindex(l_kept, r)
        return AssignmentResult(
            segments=merged,
            leakage_filter_applied=True,
            n_speakers_in_l=1 if l else 0,
            n_speakers_in_r=1 if r else 0,
            n_speakers_in_mono=0,
            l_dropped_by_leakage=l_dropped,
        )

    # ---- branch 2: stereo, diarization ON, alone ----

    def _stereo_on_alone(self, ctx: ProcessingContext) -> AssignmentResult:
        l = [
            Segment(id=i, start=t.start, end=t.end, speaker="you", text=t.text)
            for i, t in enumerate(ctx.left_segments or [])
        ]
        r = self._assign_segment_speakers(
            ctx.right_segments or [],
            ctx.right_speakers or [],
            prefix="remote",
        )
        l_kept, l_dropped = self._apply_leakage(l, r, ctx)
        merged = self._merge_and_reindex(l_kept, r)
        return AssignmentResult(
            segments=merged,
            leakage_filter_applied=True,
            n_speakers_in_l=1 if l else 0,
            n_speakers_in_r=_count_distinct_speakers(r),
            n_speakers_in_mono=0,
            l_dropped_by_leakage=l_dropped,
        )

    # ---- branch 3: stereo, diarization ON, not alone ----

    def _stereo_on_not_alone(self, ctx: ProcessingContext) -> AssignmentResult:
        l = self._assign_segment_speakers(
            ctx.left_segments or [],
            ctx.left_speakers or [],
            prefix="local",
        )
        r = self._assign_segment_speakers(
            ctx.right_segments or [],
            ctx.right_speakers or [],
            prefix="remote",
        )
        l_kept, l_dropped = self._apply_leakage(l, r, ctx)
        merged = self._merge_and_reindex(l_kept, r)
        return AssignmentResult(
            segments=merged,
            leakage_filter_applied=True,
            n_speakers_in_l=_count_distinct_speakers(l),
            n_speakers_in_r=_count_distinct_speakers(r),
            n_speakers_in_mono=0,
            l_dropped_by_leakage=l_dropped,
        )

    # ---- branch 4: mono, diarization ON ----

    def _mono_on(self, ctx: ProcessingContext) -> AssignmentResult:
        mono = self._assign_segment_speakers(
            ctx.mono_segments or [],
            ctx.mono_speakers or [],
            prefix="speaker",
        )
        merged = self._merge_and_reindex(mono)
        return AssignmentResult(
            segments=merged,
            leakage_filter_applied=False,
            n_speakers_in_l=0,
            n_speakers_in_r=0,
            n_speakers_in_mono=_count_distinct_speakers(mono),
            l_dropped_by_leakage=0,
        )

    # ---- branch 5: mono, diarization OFF ----

    def _mono_off(self, ctx: ProcessingContext) -> AssignmentResult:
        mono = [
            Segment(id=i, start=t.start, end=t.end, speaker=None, text=t.text)
            for i, t in enumerate(ctx.mono_segments or [])
        ]
        merged = self._merge_and_reindex(mono)
        return AssignmentResult(
            segments=merged,
            leakage_filter_applied=False,
            n_speakers_in_l=0,
            n_speakers_in_r=0,
            n_speakers_in_mono=0,
            l_dropped_by_leakage=0,
        )

    # ---- helpers ----

    def _assign_segment_speakers(
        self,
        transcribed: list[TranscribedSegment],
        cluster_per_segment: list[SpeakerSegment],
        *,
        prefix: SpeakerPrefix,
    ) -> list[Segment]:
        """Map each TranscribedSegment to a stable {prefix}_N speaker label.

        Match T <-> S by max temporal overlap; if zero overlap (rare,
        hits when Whisper's window edge sits just outside the VAD
        speech_segment that drove diarization), fall back to the
        nearest S by center distance. Renumber raw cluster ids in
        first-seen-by-timeline order so "speaker_1" is always the
        person who spoke first in the recording.
        """
        if not transcribed:
            return []
        if not cluster_per_segment:
            # Diarization produced no windows for this channel while
            # Whisper still emitted segments. Happens when VAD found no
            # speech (whole-file fallback transcription of near-silence,
            # possibly hallucinated) or speech was too short to embed.
            # Degrade to a single speaker instead of failing the job —
            # with auto-confirmed recordings diarization is always on,
            # so a silent recording must not be a hard failure.
            log_event(
                logger,
                "speaker_assignment_no_clusters_fallback",
                {"n_transcribed": len(transcribed), "prefix": prefix},
            )
            return [
                Segment(
                    id=i,
                    start=t.start,
                    end=t.end,
                    speaker=f"{prefix}_1",
                    text=t.text,
                )
                for i, t in enumerate(transcribed)
            ]

        mapping: dict[int, int] = {}

        def reindex(raw_cid: int) -> int:
            if raw_cid not in mapping:
                mapping[raw_cid] = len(mapping) + 1
            return mapping[raw_cid]

        out: list[Segment] = []
        for i, t in enumerate(transcribed):
            best_idx = -1
            best_overlap = 0.0
            for j, s in enumerate(cluster_per_segment):
                ov = max(0.0, min(t.end, s.end) - max(t.start, s.start))
                if ov > best_overlap:
                    best_overlap = ov
                    best_idx = j
            if best_idx == -1:
                t_center = (t.start + t.end) / 2.0
                best_idx = min(
                    range(len(cluster_per_segment)),
                    key=lambda j: abs(
                        ((cluster_per_segment[j].start + cluster_per_segment[j].end) / 2.0)
                        - t_center
                    ),
                )
            raw_cid = cluster_per_segment[best_idx].cluster_id
            cid = reindex(raw_cid)
            out.append(
                Segment(
                    id=i,
                    start=t.start,
                    end=t.end,
                    speaker=f"{prefix}_{cid}",
                    text=t.text,
                )
            )
        return out

    def _apply_leakage(
        self,
        l: list[Segment],
        r: list[Segment],
        ctx: ProcessingContext,
    ) -> tuple[list[Segment], int]:
        if not l:
            return [], 0
        if not r:
            return l, 0

        # One file read per channel for the whole pass.
        if ctx.left_audio_path is not None:
            l_rms = compute_rms_for_segments(ctx.left_audio_path, l)
        else:
            l_rms = [0.0] * len(l)
        if ctx.right_audio_path is not None:
            r_rms_at_l = compute_rms_for_segments(ctx.right_audio_path, l)
        else:
            r_rms_at_l = [0.0] * len(l)

        # Pre-normalise R tokens once. On a 60-minute call this saves
        # tens of thousands of redundant regex splits.
        r_tokens_by_idx: dict[int, set[str]] = {
            i: _norm_tokens(r_seg.text) for i, r_seg in enumerate(r)
        }

        kept: list[Segment] = []
        dropped = 0
        for i, l_seg in enumerate(l):
            if self._leakage_drop(
                l_seg, r, r_tokens_by_idx, l_rms[i], r_rms_at_l[i]
            ):
                dropped += 1
                continue
            kept.append(l_seg)
        return kept, dropped

    def _leakage_drop(
        self,
        l_seg: Segment,
        r_segments: list[Segment],
        r_tokens_by_idx: dict[int, set[str]],
        l_rms: float,
        r_rms_at_l_window: float,
    ) -> bool:
        # Stage 1: text dedup — semantic, cheaper, short-circuit early.
        l_tokens = _norm_tokens(l_seg.text)
        if l_tokens:
            for i, r_seg in enumerate(r_segments):
                if (
                    r_seg.end < l_seg.start - self.DT
                    or r_seg.start > l_seg.end + self.DT
                ):
                    continue
                if l_tokens & r_tokens_by_idx[i]:
                    return True

        # Stage 2: energy ratio. mic_rms much quieter than sys_rms while
        # sys is above silence floor -> mic is picking up echo, not a
        # real local voice.
        if (
            l_rms < self.K_RATIO * r_rms_at_l_window
            and r_rms_at_l_window > self.SILENCE_THRESHOLD
        ):
            return True
        return False

    def _merge_and_reindex(self, *sources: list[Segment]) -> list[Segment]:
        pool: list[Segment] = []
        for src in sources:
            pool.extend(src)
        pool.sort(key=lambda s: (s.start, s.end))
        return [
            Segment(
                id=i,
                start=s.start,
                end=s.end,
                speaker=s.speaker,
                text=s.text,
            )
            for i, s in enumerate(pool)
        ]

    def _log(
        self,
        job_id: str | None,
        ctx: ProcessingContext,
        result: AssignmentResult,
        *,
        elapsed: float,
    ) -> None:
        log_event(
            logger,
            "speaker_assignment_complete",
            {
                "job_id": job_id,
                "scenario": ctx.scenario,
                "diarization_enabled": ctx.diarization_enabled,
                "user_was_not_alone_in_room": ctx.user_was_not_alone_in_room,
                "n_speakers_hint": ctx.n_speakers_hint,
                "segments_in_l": len(ctx.left_segments) if ctx.left_segments else 0,
                "segments_in_r": len(ctx.right_segments) if ctx.right_segments else 0,
                "segments_in_mono": (
                    len(ctx.mono_segments) if ctx.mono_segments else 0
                ),
                "segments_out": len(result.segments),
                "l_dropped_by_leakage": result.l_dropped_by_leakage,
                "n_speakers_in_l": result.n_speakers_in_l,
                "n_speakers_in_r": result.n_speakers_in_r,
                "n_speakers_in_mono": result.n_speakers_in_mono,
                "leakage_filter_applied": result.leakage_filter_applied,
                "processing_time_seconds": round(elapsed, 3),
            },
        )
