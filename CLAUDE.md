# Transcriber App — Claude Code Context

## Product Goal
Local desktop app for macOS Apple Silicon (Tahoe 26.4.1+) that records meetings (both online with dual-channel mic+system capture AND in-person with mono mic) and transcribes long audio/video files fully on-device with MLX Whisper. Supports optional per-job speaker diarization for cases with multiple speakers per channel.

Primary goals: reliability, privacy, queue processing, markdown export, predictable behavior across three capture scenarios (online with headphones, online without headphones, in-person room).

## Target Platform (Non-Negotiable)
- macOS Apple Silicon only.
- Tahoe 26.4.1 as primary target.
- macOS 14.2 as minimum supported (for Process Tap).
- No Windows, no Linux, no Intel Mac support in v1.

## MVP Scope
Included:
- Local file upload (drag-and-drop).
- Queue-based transcription, one active ASR job at a time.
- Three capture scenarios:
  A) Online meeting via Mac (dual-channel: L=mic, R=system via CoreAudio Process Tap + sounddevice).
  B) In-person meeting via Mac (mono via sounddevice mic only, no Process Tap).
  C) Uploaded file (mono or stereo, auto-detected).
- Separate transcription of mic and system channels (for A), merged by timestamps.
- Two-stage leakage filter (text dedup + RMS energy) for online dual-channel without headphones.
- **Per-job optional diarization** via Resemblyzer + sklearn AgglomerativeClustering (offline, no HuggingFace).
- Markdown export with "Вы"/"Собеседник" labels (no diarization) or named speakers (with diarization).
- Speaker rename via UI click, stored in transcript JSON as `speaker_display_names`.
- Capability probe, model manager with HF→ModelScope→manual fallback, diagnostic bundle.

Excluded from MVP:
- Summaries, chapterization, any LLM post-processing.
- Cross-platform support (Windows / Linux).
- In-app media player with seek.
- Parallel ASR jobs.
- Video capture.
- Automatic speaker name detection from conversation content.
- Voice fingerprint identification across meetings.
- pyannote.audio or any gated HuggingFace diarization models.

## Tech Stack
- Desktop shell: Electron + React + TypeScript + Vite.
- Backend: Python 3.11 (python.org or Homebrew) + FastAPI on 127.0.0.1:8765.
- ASR: mlx-whisper with mlx-community/whisper-large-v3-turbo.
- VAD: silero-vad before Whisper, always on.
- **Diarization: Resemblyzer (MIT, offline, ~17MB model) + sklearn AgglomerativeClustering. No pyannote, no HuggingFace gated models.**
- Mic capture: sounddevice (PortAudio).
- System capture: direct CoreAudio IOProc, NEVER via PortAudio.
- macOS bindings: pyobjc-framework-CoreAudio, pyobjc-framework-Cocoa, pyobjc-framework-AVFoundation.
- Preprocessing: ffmpeg (LGPL build, in extraResources).
- Packaging: PyInstaller onedir + electron-builder + codesign with a STABLE local self-signed identity ("TranscriberApp Local Signing"), ad-hoc only as fallback.

## Non-Negotiable Rules
- Never run heavy ASR or diarization in Electron main or renderer process.
- Never open the tap-aggregate device through PortAudio/sounddevice. Use direct CoreAudio IOProc only.
- Never reorder the recording startup sequence. Required: tap+aggregate setup → mic start → tap IOProc start.
- Never skip phantom aggregate cleanup at backend start.
- Never downmix dual-channel recording to mono before per-channel transcription.
- Never bundle Whisper models or Resemblyzer models inside the installer.
- Never change transcript schema without bumping `transcript_version`. Current version: 2.
- Never loosen Python or npm dependency pins without explicit instruction.
- Never call out to the network after model download is complete.
- Never change `multiprocessing.freeze_support()` position (must be first executable line of backend/main.py).
- Never change the bundle ID `com.transcriberapp.desktop`.
- Never use BlackHole, Multi-Output Device, Loopback, or any third-party audio driver.
- Never silently switch ASR engine from MLX to faster-whisper, even if you "know" a way.
- Never use pyannote.audio or HuggingFace gated models for diarization.
- **Diarization is a PER-JOB option, never a global setting.** For uploaded files: show confirmation card before transcription with diarization checkbox, diarization OFF by default, user must explicitly enable per job.
- **Recording-originated jobs skip the confirmation card**: on /recording/stop the backend auto-confirms the job with diarization ON and auto speaker count (n_speakers_hint=None). ConfirmationCard is the fallback if auto-confirm is skipped.
- **Speaker names ("Иван", "Mary") are NEVER detected automatically.** Always start as `speaker_N` / `remote_N` / `local_N`. User renames via UI click.
- For online dual-channel: L-channel is diarized ONLY if user explicitly checks "Я был не один в комнате". Otherwise L → "you" as single label.
- For online dual-channel: R-channel is diarized only when diarization is ON. Otherwise R → "remote" as single label.
- For mono files: diarization applies to the whole file. If OFF, `speaker` field is `null` (no labels in Markdown).

## Architecture
- Electron starts backend through a supervisor with controlled retry on first failure.
- Backend exposes REST API on 127.0.0.1:8765 with /health, /settings/capabilities, /jobs, /recording, /export, /diagnostics, /transcripts.
- Job state machine includes `awaiting_confirmation` state — between file ingestion and queue, user confirms transcription parameters (diarization on/off, n_speakers, was_not_alone).
- Queue allows only one active ASR job and one preprocessing task at a time.
- Recording supports two modes: online_meeting (dual-channel via Process Tap) and in_person_meeting (mono via mic only).
- Each backend start runs capability probe and phantom aggregate cleanup.
- Diagnostic bundle export is required.
- capture/jazz_watcher.py polls CoreAudio process objects (1 Hz) and auto-STARTS an online_meeting recording when a SaluteJazz meeting begins; stop is always manual. Toggle: app_settings.jazz_autorecord_enabled (default true). It POSTs to our own /recording/start — never bypasses the API start sequence. Two source kinds: the desktop app (salutejazz.jazz-app*, trigger = sound flag; lobby mic-only does not fire) and browsers (Yandex Browser, Comet; trigger = browser mic flag confirmed by an AppleScript tab-URL check for jazz.sber.ru — needs one-time macOS Automation consent per browser).

## File Ownership
- electron/: only desktop shell, IPC, backend supervision.
- renderer/: only UI and client-side state.
- backend/api/: HTTP endpoints only.
- backend/asr/: transcription pipeline, VAD, diarization, speaker assignment, leakage filter.
- backend/capture/: capture providers, CoreAudio IOProc, aggregate management.
- backend/core/: storage, config, queue, diagnostics, logging.

## Working Style for Claude Code
1. Always show implementation plan first.
2. Wait for confirmation before editing files.
3. Work module by module, phase by phase.
4. Keep diffs small.
5. Do not refactor unrelated files.
6. Do not "freshen up" dependencies as part of any task.
7. Never silently skip codesigning in build scripts. Prefer the stable local identity "TranscriberApp Local Signing" (scripts/create-signing-identity.sh); it keeps the TCC designated requirement constant across rebuilds so Microphone / "Screen & System Audio Recording" grants survive. Ad-hoc re-signs with a new hash every build and silently drops the System Audio Recording grant → Process Tap captures digital silence on the system-audio (R) channel while mic still works. Ad-hoc is a fallback only.
8. Never silently drop multiprocessing.freeze_support() during refactoring.
9. When unsure about HAL/CoreAudio behavior, ask. Do not invent calls.
10. Refer to docs/architecture.md for full v3 context AND docs/architecture-v4-diarization.md for v4 deltas (three scenarios, diarization, transcript_version=2). Where they conflict, v4 wins.
11. Never auto-detect speaker names from conversation content. Always start as `speaker_N` and let user rename via UI.
