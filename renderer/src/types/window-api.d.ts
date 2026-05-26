export type BackendState = 'starting' | 'warming' | 'healthy' | 'failed';

export interface BackendStatus {
  state: BackendState;
  last_error: string | null;
  retry_count: number;
  child_pid: number | null;
}

export interface ShowOpenDialogOptions {
  properties?: ('openFile' | 'openDirectory' | 'multiSelections')[];
  filters?: { name: string; extensions: string[] }[];
  defaultPath?: string;
}

export interface ShowOpenDialogResult {
  canceled: boolean;
  filePaths: string[];
}

export interface ShowSaveDialogOptions {
  defaultPath?: string;
  filters?: { name: string; extensions: string[] }[];
}

export interface ShowSaveDialogResult {
  canceled: boolean;
  /** Normalized from Electron's `string | undefined` to `string | null`. */
  filePath: string | null;
}

export interface TranscriberApi {
  getBackendStatus(): Promise<BackendStatus>;
  retryBackend(): Promise<BackendStatus>;
  onBackendStatusChange(listener: (status: BackendStatus) => void): () => void;
  openExternalLink(url: string): Promise<void>;
  openFolder(path: string): Promise<void>;
  showOpenDialog(opts?: ShowOpenDialogOptions): Promise<ShowOpenDialogResult>;
  showSaveDialog(opts?: ShowSaveDialogOptions): Promise<ShowSaveDialogResult>;
  /**
   * Synchronous. Returns absolute path for a File from drag-and-drop or
   * <input type="file">. Empty string for blob-backed File objects
   * (URL.createObjectURL). Callers must filter empty paths.
   */
  getDroppedFilePath(file: File): string;
}

declare global {
  interface Window {
    api: TranscriberApi;
  }
}
