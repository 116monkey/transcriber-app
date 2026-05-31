/**
 * Models API client.
 *
 * Mirrors the shapes in backend/api/models.py. Three-tier install
 * (HF → ModelScope → manual placement) lives entirely on the backend;
 * the client only kicks off the task and polls progress.
 */

import { request } from './http';

export type Preset = 'fast' | 'balanced' | 'max_quality';

export type InstallState =
  | 'pending'
  | 'downloading'
  | 'installed'
  | 'failed'
  | 'manual_required';

export interface ModelsStatus {
  installed: Preset[];
  missing: Preset[];
  network: { hf: boolean; modelscope: boolean };
}

export interface InstallStarted {
  task_id: string;
  preset: Preset;
  state: InstallState;
}

export interface ManualPlacementFile {
  name: string;
  url: string;
  target: string;
}

export interface ManualPlacement {
  files: ManualPlacementFile[];
  target_dir: string;
}

export interface InstallStatus {
  task_id: string;
  preset: Preset;
  model_id: string;
  state: InstallState;
  percent: number | null;
  tried: string[];
  error: string | null;
  manual: ManualPlacement | null;
}

export interface VerifyFileResult {
  name: string;
  present: boolean;
  sha256_match: boolean | null;
}

export interface VerifyResult {
  preset: Preset;
  model_id: string;
  ok: boolean;
  files: VerifyFileResult[];
}

export const models = {
  getStatus(): Promise<ModelsStatus> {
    return request<ModelsStatus>({ method: 'GET', path: '/models/status' });
  },

  install(preset: Preset): Promise<InstallStarted> {
    return request<InstallStarted>({
      method: 'POST',
      path: '/models/install',
      body: { preset },
    });
  },

  getInstallStatus(taskId: string): Promise<InstallStatus> {
    return request<InstallStatus>({
      method: 'GET',
      path: `/models/install/${encodeURIComponent(taskId)}`,
    });
  },

  verify(preset: Preset): Promise<VerifyResult> {
    return request<VerifyResult>({
      method: 'POST',
      path: '/models/verify',
      body: { preset },
    });
  },
};
