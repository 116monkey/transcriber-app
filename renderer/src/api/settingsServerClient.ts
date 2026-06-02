/**
 * Server-backed settings API client.
 *
 * Mirrors backend/api/settings.py (GET/PATCH /settings) and
 * backend/api/diagnostics.py (GET /diagnostics/bundle). All calls go
 * through the shared `request` helper from http.ts so error semantics
 * and JSON parsing match every other client.
 *
 * No heavy work in the renderer — bundle assembly happens on the
 * backend; this client only triggers it and receives the on-disk path.
 */

import { request } from './http';
import type {
  AppSettings,
  AppSettingsPatch,
  DiagnosticBundleResponse,
} from '../types/backend';

export const settingsServer = {
  getSettings(): Promise<AppSettings> {
    return request<AppSettings>({ method: 'GET', path: '/settings' });
  },

  patchSettings(patch: AppSettingsPatch): Promise<AppSettings> {
    return request<AppSettings>({
      method: 'PATCH',
      path: '/settings',
      body: patch,
    });
  },

  exportDiagnosticBundle(): Promise<DiagnosticBundleResponse> {
    return request<DiagnosticBundleResponse>({
      method: 'GET',
      path: '/diagnostics/bundle',
    });
  },
};
