from __future__ import annotations

import json
import logging
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from ..core.logging_setup import get_logger, log_event

logger = get_logger("asr.ffmpeg")

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset(
    {".mp3", ".wav", ".m4a", ".aac", ".mp4", ".mov", ".mkv", ".webm"}
)

TARGET_SAMPLE_RATE = 16000


@dataclass(frozen=True)
class PreprocessedAudio:
    channels: int
    left_path: Path
    duration_seconds: float
    source_path: Path
    right_path: Path | None = None
    sample_rate: int = TARGET_SAMPLE_RATE


class FfmpegError(Exception):
    pass


class FfmpegPreprocessor:
    def __init__(self, ffmpeg_path: str | None, work_dir: Path) -> None:
        if not ffmpeg_path:
            raise FfmpegError("ffmpeg_not_found")
        self._ffmpeg_path = ffmpeg_path
        self._ffprobe_path = self._resolve_ffprobe(ffmpeg_path)
        self._work_dir = work_dir
        self._work_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _resolve_ffprobe(ffmpeg_path: str) -> str | None:
        sibling = Path(ffmpeg_path).with_name("ffprobe")
        if sibling.is_file():
            return str(sibling)
        import shutil

        return shutil.which("ffprobe")

    def probe_channels(self, input_path: Path) -> int:
        """Return the number of audio channels for input_path.

        Thin public wrapper over the existing _probe pipeline used by
        QueueManager._detect_scenario at job submission time. Raises
        FfmpegError on probe failure (same path as preprocess()).
        """
        return int(self._probe(input_path)["channels"])

    def preprocess(self, input_path: Path, job_id: str) -> PreprocessedAudio:
        if not input_path.is_file():
            raise FfmpegError(f"input_not_found: {input_path}")
        suffix = input_path.suffix.lower()
        if suffix not in SUPPORTED_EXTENSIONS:
            raise FfmpegError(f"unsupported_extension: {suffix}")

        out_dir = self._work_dir / job_id
        out_dir.mkdir(parents=True, exist_ok=True)

        started_at = time.monotonic()
        probe = self._probe(input_path)
        channels = probe["channels"]
        duration = probe["duration"]

        log_event(
            logger,
            "ffmpeg_start",
            {
                "job_id": job_id,
                "input": str(input_path),
                "channels": channels,
                "duration_s": duration,
            },
        )

        left_path = out_dir / "left.wav"
        right_path: Path | None = None

        if channels >= 2:
            self._extract_channel(input_path, left_path, channel_index=0)
            right_path = out_dir / "right.wav"
            self._extract_channel(input_path, right_path, channel_index=1)
            out_channels = 2
        else:
            self._downmix_mono(input_path, left_path)
            out_channels = 1

        elapsed = time.monotonic() - started_at
        log_event(
            logger,
            "ffmpeg_complete",
            {
                "job_id": job_id,
                "channels": out_channels,
                "duration_s": duration,
                "elapsed_s": round(elapsed, 3),
                "left_path": str(left_path),
                "right_path": str(right_path) if right_path else None,
            },
        )

        return PreprocessedAudio(
            channels=out_channels,
            left_path=left_path,
            right_path=right_path,
            duration_seconds=duration,
            source_path=input_path,
            sample_rate=TARGET_SAMPLE_RATE,
        )

    def _probe(self, input_path: Path) -> dict:
        if self._ffprobe_path:
            return self._probe_with_ffprobe(input_path)
        return self._probe_with_ffmpeg_stderr(input_path)

    def _probe_with_ffprobe(self, input_path: Path) -> dict:
        cmd = [
            self._ffprobe_path,
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=channels:format=duration",
            "-of",
            "json",
            str(input_path),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30.0, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise FfmpegError(f"ffprobe_failed: {exc}") from exc
        if proc.returncode != 0:
            raise FfmpegError(
                f"ffprobe_returned_{proc.returncode}: {proc.stderr.strip()[:500]}"
            )
        try:
            data = json.loads(proc.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise FfmpegError(f"ffprobe_invalid_json: {exc}") from exc
        streams = data.get("streams") or []
        if not streams:
            raise FfmpegError("no_audio_stream")
        channels = int(streams[0].get("channels") or 0)
        if channels < 1:
            raise FfmpegError("zero_channel_audio")
        duration_raw = (data.get("format") or {}).get("duration")
        try:
            duration = float(duration_raw) if duration_raw is not None else 0.0
        except (TypeError, ValueError):
            duration = 0.0
        return {"channels": channels, "duration": duration}

    _STDERR_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)")
    _STDERR_AUDIO_RE = re.compile(r"Audio:\s*[^,]+,\s*\d+\s*Hz,\s*([^,]+)")

    def _probe_with_ffmpeg_stderr(self, input_path: Path) -> dict:
        cmd = [self._ffmpeg_path, "-hide_banner", "-i", str(input_path)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30.0, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise FfmpegError(f"ffmpeg_probe_failed: {exc}") from exc
        stderr = proc.stderr or ""
        m_dur = self._STDERR_DURATION_RE.search(stderr)
        duration = 0.0
        if m_dur:
            h, mn, sc = m_dur.groups()
            duration = int(h) * 3600 + int(mn) * 60 + float(sc)
        m_aud = self._STDERR_AUDIO_RE.search(stderr)
        if not m_aud:
            raise FfmpegError("no_audio_stream")
        layout = m_aud.group(1).strip().lower()
        if "stereo" in layout or "2 channels" in layout:
            channels = 2
        elif "mono" in layout or "1 channel" in layout:
            channels = 1
        else:
            m_n = re.search(r"(\d+)\s*channels", layout)
            channels = int(m_n.group(1)) if m_n else 1
        return {"channels": channels, "duration": duration}

    def _downmix_mono(self, input_path: Path, output_path: Path) -> None:
        cmd = [
            self._ffmpeg_path,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(input_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(TARGET_SAMPLE_RATE),
            "-c:a",
            "pcm_s16le",
            str(output_path),
        ]
        self._run_ffmpeg(cmd, stage="downmix_mono")

    def _extract_channel(self, input_path: Path, output_path: Path, *, channel_index: int) -> None:
        cmd = [
            self._ffmpeg_path,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(input_path),
            "-vn",
            "-af",
            f"pan=mono|c0=c{channel_index}",
            "-ar",
            str(TARGET_SAMPLE_RATE),
            "-c:a",
            "pcm_s16le",
            str(output_path),
        ]
        self._run_ffmpeg(cmd, stage=f"extract_channel_{channel_index}")

    def _run_ffmpeg(self, cmd: list[str], *, stage: str) -> None:
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3600.0, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            log_event(
                logger,
                "ffmpeg_subprocess_error",
                {"stage": stage, "error": repr(exc)},
                level=logging.ERROR,
            )
            raise FfmpegError(f"ffmpeg_{stage}_failed: {exc}") from exc
        if proc.returncode != 0:
            tail = (proc.stderr or "").strip()[-500:]
            log_event(
                logger,
                "ffmpeg_nonzero_exit",
                {"stage": stage, "returncode": proc.returncode, "stderr_tail": tail},
                level=logging.ERROR,
            )
            raise FfmpegError(f"ffmpeg_{stage}_returned_{proc.returncode}: {tail}")
