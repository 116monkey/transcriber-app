export type BackendState = 'starting' | 'warming' | 'healthy' | 'failed';

export interface BackendStatus {
  state: BackendState;
  last_error: string | null;
  retry_count: number;
  child_pid: number | null;
}

export const IPC_CHANNELS = {
  backendStatusGet: 'backend:status:get',
  backendRetry: 'backend:retry',
  backendStatusChanged: 'backend:status:changed',
  shellOpenExternal: 'shell:open-external',
  shellOpenFolder: 'shell:open-folder',
  dialogShowOpen: 'dialog:show-open',
  dialogShowSave: 'dialog:show-save',
} as const;
