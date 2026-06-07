/**
 * /recording/* client. Mirrors backend/api/recording.py (POST
 * /recording/start, POST /recording/stop, GET /recording/status). All
 * calls go through the shared `request` helper from http.ts so error
 * semantics and JSON parsing match every other client.
 *
 * Backend errors (recording.py:122-145) come back as BackendError whose
 * `detail` carries a structured JSON body (e.g.
 * { error: 'screen_recording_permission_denied', raw_status, message }).
 * Callers that need to discriminate should read `error.detail`, not
 * just `error.status`. See the docstring at the top of recording.py
 * for the full HTTP-code matrix.
 */

import { request } from './http';
import type {
  RecordingStatusResponse,
  StartRecordingRequest,
  StartRecordingResponse,
  StopRecordingResponse,
} from '../types/backend';

export const recordingServer = {
  start(body: StartRecordingRequest): Promise<StartRecordingResponse> {
    return request<StartRecordingResponse>({
      method: 'POST',
      path: '/recording/start',
      body,
    });
  },

  stop(): Promise<StopRecordingResponse> {
    return request<StopRecordingResponse>({
      method: 'POST',
      path: '/recording/stop',
    });
  },

  getStatus(): Promise<RecordingStatusResponse> {
    return request<RecordingStatusResponse>({
      method: 'GET',
      path: '/recording/status',
    });
  },
};
