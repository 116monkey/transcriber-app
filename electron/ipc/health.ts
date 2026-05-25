import { ipcMain, shell } from 'electron';
import type { BackendSupervisor } from '../backend-supervisor';
import { IPC_CHANNELS } from '../types';

export function registerIpcHandlers(supervisor: BackendSupervisor): void {
  ipcMain.handle(IPC_CHANNELS.backendStatusGet, () => supervisor.getStatus());

  // start() resets retry_count to 0, so the UI Retry button restores the
  // auto-retry-once budget after a final failed state.
  ipcMain.handle(IPC_CHANNELS.backendRetry, () => supervisor.start());

  ipcMain.handle(
    IPC_CHANNELS.shellOpenExternal,
    async (_event, rawUrl: unknown): Promise<void> => {
      if (typeof rawUrl !== 'string') {
        throw new Error('openExternalLink: url must be a string');
      }
      let parsed: URL;
      try {
        parsed = new URL(rawUrl);
      } catch {
        throw new Error(`openExternalLink: invalid URL: ${rawUrl}`);
      }
      if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
        throw new Error(
          `openExternalLink: only http(s) protocols allowed, got "${parsed.protocol}"`,
        );
      }
      await shell.openExternal(parsed.toString());
    },
  );

  ipcMain.handle(
    IPC_CHANNELS.shellOpenFolder,
    async (_event, rawPath: unknown): Promise<void> => {
      if (typeof rawPath !== 'string' || rawPath.length === 0) {
        throw new Error('openFolder: path must be a non-empty string');
      }
      const errorMsg = await shell.openPath(rawPath);
      if (errorMsg) {
        throw new Error(`openFolder: ${errorMsg}`);
      }
    },
  );
}
