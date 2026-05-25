import { ipcMain, shell } from 'electron';
import { IPC_CHANNELS } from '../types';
import type { BackendStatus } from '../types';

const STUB_STATUS: BackendStatus = {
  state: 'starting',
  last_error: null,
  retry_count: 0,
  child_pid: null,
};

export function registerIpcHandlers(): void {
  // TODO(phase-5 #4): replace stubs with BackendSupervisor.getStatus() / .start().
  ipcMain.handle(IPC_CHANNELS.backendStatusGet, async (): Promise<BackendStatus> => {
    return STUB_STATUS;
  });

  ipcMain.handle(IPC_CHANNELS.backendRetry, async (): Promise<BackendStatus> => {
    return STUB_STATUS;
  });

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
