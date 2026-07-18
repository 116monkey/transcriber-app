/**
 * Mirror of backend pydantic schemas. Source of truth — backend/.
 * Sources (read 2026-06-02):
 *   - JobState, FailureReason:                backend/core/queue_manager.py
 *   - DetectedScenario, RecordingMode,
 *     SkippedReason, *Request/*Response:      backend/api/jobs.py
 *   - TranscriptDocument, SourceMedia,
 *     ProcessingMetadata, Diarization*,
 *     Segment, MediaType, ModelPreset,
 *     Device:                                 backend/asr/transcript_schema.py
 *   - PatchSpeakerName*:                      backend/api/transcripts.py
 *   - SaveMarkdown*:                          backend/api/export.py
 *   - Capabilities (ad-hoc dict shape):       backend/core/capability_probe.py
 *   - AppSettings, AppSettingsPatch:          backend/core/app_settings.py
 *   - DiagnosticBundleResponse (ad-hoc):      backend/api/diagnostics.py
 *
 * Keep names identical to backend. Do not rename.
 * BackendError lives in backendClient.ts (runtime class; cannot be
 * declared in a .d.ts file).
 */

// --- Enums / unions ---

export type JobState =
  | 'created'
  | 'awaiting_confirmation'
  | 'queued'
  | 'preprocessing'
  | 'transcribing'
  | 'diarization'
  | 'post_processing'
  | 'exporting'
  | 'completed'
  | 'failed';

export type FailureReason =
  | 'ffmpeg'
  | 'model_load'
  | 'vad'
  | 'transcribe'
  | 'diarization'
  | 'post_processing'
  | 'merge'
  | 'export'
  | 'internal'
  | 'interrupted_restart';

export type DetectedScenario =
  | 'online'
  | 'in_person'
  | 'uploaded_mono'
  | 'uploaded_stereo';

export type RecordingMode = 'online_meeting' | 'in_person_meeting';

export type ModelPreset = 'fast' | 'balanced' | 'max_quality';

export type MediaType = 'audio' | 'video' | 'recording';

export type Device = 'apple-silicon' | 'cpu' | 'mock';

export type SkippedReason = 'not_found' | 'not_awaiting_confirmation';

/**
 * Speaker labels follow the backend regex:
 *   ^(you|remote|local_\d+|remote_\d+|speaker_\d+)$
 * or `null` for mono-without-diarization segments.
 * Kept as `string | null` because numeric suffixes (local_1, remote_2, ...)
 * are unbounded and not expressible as a TS Literal union.
 */
export type Speaker = string | null;

// --- Jobs ---

export interface CreateJobRequest {
  file_path: string;
  language?: string;          // backend default "ru"
  preset?: ModelPreset;       // backend default "balanced"
  recording_mode?: RecordingMode | null;
}

export interface CreateJobResponse {
  job_id: string;
  state: JobState;
  detected_scenario: DetectedScenario | null;
}

export interface ConfirmParams {
  diarization_enabled: boolean;
  n_speakers_hint: number | null;       // null == "auto"; backend requires >=1 if set
  user_was_not_alone_in_room: boolean;
}

export interface ConfirmJobsRequest extends ConfirmParams {
  job_ids: string[];          // backend requires min_length=1
}

export interface SkippedJob {
  job_id: string;
  reason: SkippedReason;
  current_state: JobState | null;
}

export interface ConfirmJobsResponse {
  confirmed: string[];
  skipped: SkippedJob[];
}

export interface JobSummary {
  job_id: string;
  state: JobState;
  failure_reason: FailureReason | null;
  original_filename: string;
  language: string;
  preset: string;
  created_at: string;         // ISO-8601 with milliseconds
  updated_at: string;
  error_message: string | null;
  detected_scenario: DetectedScenario | null;
  recording_mode: RecordingMode | null;
  diarization_enabled: boolean;
  n_speakers_hint: number | null;
  user_was_not_alone_in_room: boolean;
}

export interface JobListResponse {
  jobs: JobSummary[];
}

export interface JobDetail extends JobSummary {
  file_path: string;
  transcript_path: string | null;
  transcript: TranscriptDocument | null;
}

// --- Transcript document ---

export interface SourceMedia {
  original_filename: string;
  media_type: MediaType;
  duration_seconds: number | null;
  sha256: string | null;
  is_dual_channel_recording: boolean;
}

export interface DiarizationOff {
  enabled: false;
}

export interface DiarizationOn {
  enabled: true;
  engine: string;                                 // "resemblyzer + sklearn-agglomerative" by default
  n_speakers_hint: number | 'auto' | null;
  user_was_not_alone_in_room: boolean;
  processing_time_seconds: number;
}

/** Discriminated union on `enabled` (matches backend Annotated[Union, Field(discriminator="enabled")]). */
export type DiarizationMetadata = DiarizationOff | DiarizationOn;

export interface ProcessingMetadata {
  engine: string;
  model_preset: ModelPreset;
  model_name: string;
  device: Device;
  language: string;
  vad: string | null;
  leakage_filter_applied: boolean;
  processing_time_seconds: number;
  diarization: DiarizationMetadata | null;
}

export interface Segment {
  id: number;
  start: number;
  end: number;
  speaker: Speaker;
  text: string;
}

export interface TranscriptDocument {
  /**
   * Always 2 over the wire — backend migrates v1 → v2 in-memory before
   * serialization (see load_transcript in backend/asr/transcript_schema.py).
   * On-disk files may still be v1; clients never observe that.
   */
  transcript_version: 2;
  job_id: string;
  source_media: SourceMedia;
  speaker_display_names: Record<string, string>;
  processing: ProcessingMetadata;
  segments: Segment[];
  full_text: string;
}

export interface PatchSpeakerNameRequest {
  speaker_id: string;         // backend requires min_length=1
  display_name: string;       // empty string clears the override
}

export interface PatchSpeakerNameResponse {
  speaker_display_names: Record<string, string>;
}

// --- Export ---

export interface SaveMarkdownRequest {
  target_path: string;
}

export interface SaveMarkdownResponse {
  target_path: string;        // absolute, resolved server-side
  bytes_written: number;
}

// --- Capabilities (GET /settings/capabilities) ---

export interface OsCapabilities {
  name: string;               // "macOS"
  version: string;
  is_apple_silicon: boolean;
}

export type MicPermission =
  | 'authorized'
  | 'denied'
  | 'restricted'
  | 'not_determined'
  | 'unknown';

export interface AudioCapabilities {
  process_tap_supported: boolean;
  mic_permission_granted: MicPermission;
  default_output_device: string | null;
  phantom_aggregates_cleaned: number;
}

export interface AsrCapabilities {
  engine: string;
  model_in_cache: boolean;
  model_name: string;
}

export interface ToolsCapabilities {
  ffmpeg_path: string | null;
  ffmpeg_version: string | null;
}

export interface NetworkCapabilities {
  huggingface_reachable: boolean;
  modelscope_reachable: boolean;
}

export interface PathsCapabilities {
  models_dir: string;
  logs_dir: string;
  transcripts_dir: string;
}

export interface Capabilities {
  os: OsCapabilities;
  audio: AudioCapabilities;
  asr: AsrCapabilities;
  tools: ToolsCapabilities;
  network: NetworkCapabilities;
  paths: PathsCapabilities;
}

// --- App settings (GET/PATCH /settings) ---

export interface AppSettings {
  app_settings_version: number;       // backend default 1
  debug_tap_trace: boolean;           // backend StrictBool, default false
  /** Auto-start recording when a SaluteJazz meeting is detected. Default true. */
  jazz_autorecord_enabled: boolean;
  /**
   * Empty string means "use the backend default" (resolved server-side
   * via storage.get_effective_recordings_dir()). Non-empty MUST be an
   * absolute path — the backend's pydantic field_validator rejects
   * relative paths at PATCH time. Existence/writability is NOT checked
   * on PATCH (allows pre-configuring for an external drive that's
   * currently unplugged); checked at start-of-recording instead, where
   * a missing custom dir surfaces as HTTP 503 with
   * detail.error === "recordings_dir_unavailable".
   */
  recordings_dir: string;
}

/**
 * PATCH body. Omit a field to leave it unchanged — the backend uses
 * exclude_none=True, so the "skip" signal is an absent property, not
 * explicit null.
 */
export interface AppSettingsPatch {
  debug_tap_trace?: boolean;
  jazz_autorecord_enabled?: boolean;
  /** Empty string resets to default; absolute paths only. See AppSettings. */
  recordings_dir?: string;
}

// --- Diagnostics (GET /diagnostics/bundle) ---

export interface DiagnosticBundleResponse {
  path: string;                       // absolute path on backend host
  filename: string;
  size_bytes: number;
}

// --- Recording (POST /recording/start, POST /recording/stop, GET /recording/status) ---
// Source: backend/api/recording.py:43-76 (commit b351b12).

/**
 * Recording-mode discriminator on the /recording/* surface. Mirrors
 * `ApiRecordingMode` from backend/api/recording.py:43.
 *
 * Intentionally a separate alias from `RecordingMode` (the /jobs/*
 * surface, line 54 above) even though the string values coincide
 * today. /recording/* and /jobs/* are independent backend contracts;
 * collapsing them behind one TS type would silently couple two modules
 * whose value sets may drift in the future.
 */
export type ApiRecordingMode = 'online_meeting' | 'in_person_meeting';

/**
 * Recorder lifecycle state. Mirrors the inline Literal in
 * backend/api/recording.py:69, which in turn surfaces
 * RecorderStatus.state from backend/capture/base.py.
 */
export type RecordingState =
  | 'idle'
  | 'setting_up'
  | 'recording'
  | 'stopping'
  | 'failed';

export interface StartRecordingRequest {
  mode: ApiRecordingMode;
}

export interface StartRecordingResponse {
  recording_id: string;
  mode: ApiRecordingMode;
  file_path: string;
  started_at: string;          // ISO-8601 from RecorderStatus.started_at
}

export interface StopRecordingResponse {
  recording_id: string;
  file_path: string;
  mode: ApiRecordingMode;
  channels: number;
  sample_rate: number;
  duration_seconds: number;
  job_id: string;
  /**
   * 'queued' in practice: the backend auto-confirms recording jobs on
   * stop (diarization ON, auto speaker count). Falls back to
   * 'awaiting_confirmation' only if auto-confirm was skipped. Typed as
   * the full `JobState` union to mirror the backend Pydantic model 1:1
   * rather than narrowing on the client side.
   */
  job_state: JobState;
}

export interface RecordingStatusResponse {
  state: RecordingState;
  recording_id: string | null;
  mode: ApiRecordingMode | null;
  started_at: string | null;
  duration_seconds: number;
  sample_count: number;
  file_path: string | null;
  error: string | null;
}
