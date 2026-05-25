import { contextBridge, ipcRenderer } from 'electron';
import type { IpcRendererEvent } from 'electron';
import { IPC_CHANNELS } from './types';
import type { BackendStatus } from './types';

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
};

contextBridge.exposeInMainWorld('api', api);

export type Api = typeof api;
