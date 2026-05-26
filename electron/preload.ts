import { contextBridge, ipcRenderer, webUtils } from 'electron';
import type { IpcRendererEvent } from 'electron';
import { IPC_CHANNELS } from './types';
import type { BackendStatus } from './types';
import type {
  ShowOpenDialogOptions,
  ShowOpenDialogResult,
  ShowSaveDialogOptions,
  ShowSaveDialogResult,
} from './ipc/dialogs';

type StatusListener = (status: BackendStatus) => void;

const api = {
  getBackendStatus(): Promise<BackendStatus> {
    return ipcRenderer.invoke(IPC_CHANNELS.backendStatusGet);
  },
  retryBackend(): Promise<BackendStatus> {
    return ipcRenderer.invoke(IPC_CHANNELS.backendRetry);
  },
  onBackendStatusChange(listener: StatusListener): () => void {
    const wrapped = (_event: IpcRendererEvent, status: BackendStatus): void => {
      listener(status);
    };
    ipcRenderer.on(IPC_CHANNELS.backendStatusChanged, wrapped);
    return () => {
      ipcRenderer.removeListener(IPC_CHANNELS.backendStatusChanged, wrapped);
    };
  },
  openExternalLink(url: string): Promise<void> {
    return ipcRenderer.invoke(IPC_CHANNELS.shellOpenExternal, url);
  },
  openFolder(path: string): Promise<void> {
    return ipcRenderer.invoke(IPC_CHANNELS.shellOpenFolder, path);
  },
  showOpenDialog(opts?: ShowOpenDialogOptions): Promise<ShowOpenDialogResult> {
    return ipcRenderer.invoke(IPC_CHANNELS.dialogShowOpen, opts);
  },
  showSaveDialog(opts?: ShowSaveDialogOptions): Promise<ShowSaveDialogResult> {
    return ipcRenderer.invoke(IPC_CHANNELS.dialogShowSave, opts);
  },
  /**
   * Synchronous, preload-only. Returns the absolute filesystem path
   * for a File from drag-and-drop or <input type="file">. Returns an
   * empty string for File objects with no on-disk representation
   * (blob File from URL.createObjectURL). Callers must filter out
   * empty paths before submitting jobs.
   */
  getDroppedFilePath(file: File): string {
    return webUtils.getPathForFile(file);
  },
};

contextBridge.exposeInMainWorld('api', api);

export type Api = typeof api;
