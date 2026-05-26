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

const BASE = 'http://127.0.0.1:8765';

/**
 * Thrown by every backendClient method on non-2xx replies or transport
 * failures. `status` is the HTTP status code, or 0 if the request never
 * reached the server. `detail` is the parsed JSON body when present,
 * the raw text otherwise, or null for empty bodies.
 */
export class BackendError extends Error {
  readonly status: number;
  readonly detail: unknown;

  constructor(status: number, detail: unknown, message?: string) {
    super(message ?? formatMessage(status, detail));
    this.name = 'BackendError';
    this.status = status;
    this.detail = detail;
  }
}

function formatMessage(status: number, detail: unknown): string {
  if (status === 0) {
    return typeof detail === 'string'
      ? `Network error: ${detail}`
      : 'Network error: backend unreachable';
  }
  // FastAPI's default error shape is { "detail": ... } — unwrap one level
  // when the inner value is a string for a more useful default message.
  if (detail && typeof detail === 'object' && 'detail' in detail) {
    const inner = (detail as { detail: unknown }).detail;
    if (typeof inner === 'string') return `Backend ${status}: ${inner}`;
  }
  return `Backend ${status}`;
}

type HttpMethod = 'GET' | 'POST' | 'PATCH' | 'DELETE';

interface RequestOptions {
  method: HttpMethod;
  path: string;
  body?: unknown;
}

async function request<T>(opts: RequestOptions): Promise<T> {
  const init: RequestInit = {
    method: opts.method,
    headers:
      opts.body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
  };

  let response: Response;
  try {
    response = await fetch(BASE + opts.path, init);
  } catch (e) {
    throw new BackendError(0, e instanceof Error ? e.message : String(e));
  }

  if (response.status === 204) {
    return undefined as T;
  }

  const text = await response.text();
  const parsed: unknown = text.length === 0 ? null : safeParseJson(text);

  if (!response.ok) {
    throw new BackendError(response.status, parsed);
  }
  return parsed as T;
}

async function textRequest(method: HttpMethod, path: string): Promise<string> {
  let response: Response;
  try {
    response = await fetch(BASE + path, { method });
  } catch (e) {
    throw new BackendError(0, e instanceof Error ? e.message : String(e));
  }
  const body = await response.text();
  if (!response.ok) {
    const detail = body.length === 0 ? null : safeParseJson(body);
    throw new BackendError(response.status, detail);
  }
  return body;
}

function safeParseJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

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

  cancelAwaiting(jobId: string): Promise<void> {
    return request<void>({
      method: 'DELETE',
      path: `/jobs/${encodeURIComponent(jobId)}/cancel`,
    });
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
