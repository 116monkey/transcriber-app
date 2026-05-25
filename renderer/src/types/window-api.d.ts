export type BackendState = 'starting' | 'warming' | 'healthy' | 'failed';

export interface BackendStatus {
  state: BackendState;
  last_error: string | null;
  retry_count: number;
  child_pid: number | null;
}

export interface TranscriberApi {
  getBackendStatus(): Promise<BackendStatus>;
  retryBackend(): Promise<BackendStatus>;
  onBackendStatusChange(listener: (status: BackendStatus) => void): () => void;
  openExternalLink(url: string): Promise<void>;
  openFolder(path: string): Promise<void>;
}

declare global {
  interface Window {
    api: TranscriberApi;
  }
}
