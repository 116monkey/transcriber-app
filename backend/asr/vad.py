"""Voice Activity Detection wrapper around silero-vad.

ARCHITECTURE NOTE: silero-vad pip package 5.1.2 declares onnxruntime as a hard
dependency, but load_silero_vad() returns a torch JIT RecursiveScriptModule, so
the actual inference path used here is PyTorch on Apple Silicon (MPS-capable).
onnxruntime is installed transitively but NOT used. On a silero-vad upgrade,
re-verify that load_silero_vad() still returns a torch module — if the package
flips the default backend to onnxruntime, vad.py needs to be revisited.

AUDIO LOADING NOTE: silero-vad's `read_audio` delegates to torchaudio, which
needs a backend (soundfile / sox / ffmpeg-python) that we deliberately don't
install. Because every WAV reaching this module is produced by FfmpegPreprocessor
(PCM s16le, 16k, mono), we read it via the stdlib `wave` module + numpy and
hand a torch tensor directly to `get_speech_timestamps`.
"""

from __future__ import annotations

import time
import wave
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

import numpy as np

from ..core.logging_setup import get_logger, log_event

logger = get_logger("asr.vad")

DEFAULT_SAMPLING_RATE = 16000
DEFAULT_MIN_SPEECH_MS = 300
DEFAULT_MIN_SILENCE_MS = 500


@dataclass(frozen=True)
class SpeechSegment:
    start: float
    end: float


class VADError(Exception):
    pass


_model = None
_model_lock = Lock()


def _get_model():
    global _model
    if _model is None:
        with _model_lock:
            if _model is None:
                from silero_vad import load_silero_vad

                started = time.monotonic()
                _model = load_silero_vad()
                log_event(
                    logger,
                    "vad_model_loaded",
                    {"elapsed_s": round(time.monotonic() - started, 3)},
                )
    return _model


def _load_pcm16_mono_wav(audio_path: Path, expected_rate: int) -> np.ndarray:
    with wave.open(str(audio_path), "rb") as wf:
        channels = wf.getnchannels()
        sample_width = wf.getsampwidth()
        framerate = wf.getframerate()
        nframes = wf.getnframes()
        if channels != 1:
            raise VADError(f"expected_mono_got_{channels}_channels")
        if sample_width != 2:
            raise VADError(f"expected_pcm16_got_{sample_width * 8}bit")
        if framerate != expected_rate:
            raise VADError(f"expected_{expected_rate}hz_got_{framerate}hz")
        raw = wf.readframes(nframes)
    pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    return pcm


class VADProcessor:
    def __init__(
        self,
        sampling_rate: int = DEFAULT_SAMPLING_RATE,
        min_speech_duration_ms: int = DEFAULT_MIN_SPEECH_MS,
        min_silence_duration_ms: int = DEFAULT_MIN_SILENCE_MS,
    ) -> None:
        self.sampling_rate = sampling_rate
        self.min_speech_duration_ms = min_speech_duration_ms
        self.min_silence_duration_ms = min_silence_duration_ms

    def detect_speech(self, audio_path: Path, *, job_id: str | None = None) -> list[SpeechSegment]:
        import torch
        from silero_vad import get_speech_timestamps

        model = _get_model()
        started = time.monotonic()
        audio = _load_pcm16_mono_wav(audio_path, self.sampling_rate)
        audio_tensor = torch.from_numpy(audio)
        raw = get_speech_timestamps(
            audio_tensor,
            model,
            sampling_rate=self.sampling_rate,
            min_speech_duration_ms=self.min_speech_duration_ms,
            min_silence_duration_ms=self.min_silence_duration_ms,
            return_seconds=True,
        )
        segments = [SpeechSegment(start=float(t["start"]), end=float(t["end"])) for t in raw]
        total = sum(s.end - s.start for s in segments)
        log_event(
            logger,
            "vad_complete",
            {
                "job_id": job_id,
                "audio_path": str(audio_path),
                "count_speech_segments": len(segments),
                "total_speech_duration_s": round(total, 3),
                "elapsed_s": round(time.monotonic() - started, 3),
            },
        )
        return segments
