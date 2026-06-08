import { request, textRequest } from './http';
import type {
  Capabilities,
  ConfirmJobsResponse,
  ConfirmParams,
  CreateJobResponse,
  JobDetail,
  JobListResponse,
  ModelPreset,
  PatchSpeakerNameResponse,
  RecordingMode,
  SaveMarkdownResponse,
} from '../types/backend';

// Re-exported so existing consumers can keep importing BackendError from
// './backendClient' — the canonical definition now lives in ./http.
export { BackendError } from './http';

// --- API methods. Pure functions, no module-level state. ---

export const backend = {
  createJob(
    filePath: string,
    language?: string,
    preset?: ModelPreset,
    recordingMode?: RecordingMode | null,
  ): Promise<CreateJobResponse> {
    return request<CreateJobResponse>({
      method: 'POST',
      path: '/jobs',
      body: {
        file_path: filePath,
        language,
        preset,
        recording_mode: recordingMode ?? null,
      },
    });
  },

  confirmJobs(
    jobIds: string[],
    params: ConfirmParams,
  ): Promise<ConfirmJobsResponse> {
    return request<ConfirmJobsResponse>({
      method: 'POST',
      path: '/jobs/confirm',
      body: {
        job_ids: jobIds,
        diarization_enabled: params.diarization_enabled,
        n_speakers_hint: params.n_speakers_hint,
        user_was_not_alone_in_room: params.user_was_not_alone_in_room,
      },
    });
  },

  listJobs(): Promise<JobListResponse> {
    return request<JobListResponse>({ method: 'GET', path: '/jobs' });
  },

  getJob(jobId: string): Promise<JobDetail> {
    return request<JobDetail>({
      method: 'GET',
      path: `/jobs/${encodeURIComponent(jobId)}`,
    });
  },

  cancelAwaiting(jobId: string, deleteSource = false): Promise<void> {
    // When deleteSource=false the URL is identical to the pre-B1
    // canonical form so existing callers (cancelPending) stay
    // byte-for-byte compatible.
    const base = `/jobs/${encodeURIComponent(jobId)}/cancel`;
    const path = deleteSource ? `${base}?delete_source=true` : base;
    return request<void>({ method: 'DELETE', path });
  },

  deleteJob(jobId: string): Promise<void> {
    return request<void>({
      method: 'DELETE',
      path: `/jobs/${encodeURIComponent(jobId)}`,
    });
  },

  getMarkdownExport(jobId: string): Promise<string> {
    return textRequest('GET', `/export/${encodeURIComponent(jobId)}/markdown`);
  },

  saveMarkdownToPath(
    jobId: string,
    targetPath: string,
  ): Promise<SaveMarkdownResponse> {
    return request<SaveMarkdownResponse>({
      method: 'POST',
      path: `/export/${encodeURIComponent(jobId)}/save_markdown`,
      body: { target_path: targetPath },
    });
  },

  renameSpeaker(
    jobId: string,
    speakerId: string,
    displayName: string,
  ): Promise<PatchSpeakerNameResponse> {
    return request<PatchSpeakerNameResponse>({
      method: 'PATCH',
      path: `/transcripts/${encodeURIComponent(jobId)}/speaker-name`,
      body: { speaker_id: speakerId, display_name: displayName },
    });
  },

  getCapabilities(): Promise<Capabilities> {
    return request<Capabilities>({
      method: 'GET',
      path: '/settings/capabilities',
    });
  },
};
