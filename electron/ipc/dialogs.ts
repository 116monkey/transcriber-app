import {
  dialog,
  ipcMain,
  type BrowserWindow,
  type OpenDialogOptions,
  type SaveDialogOptions,
} from 'electron';
import { IPC_CHANNELS } from '../types';

// IPC contract types. Exported so preload can reuse for its
// invoke signatures without re-declaring the same shapes.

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
  /** Normalized from Electron's `string | undefined`. */
  filePath: string | null;
}

const ALLOWED_OPEN_PROPS: ReadonlySet<string> = new Set([
  'openFile',
  'openDirectory',
  'multiSelections',
]);

function sanitizeOpenOpts(raw: unknown): OpenDialogOptions {
  if (raw === undefined || raw === null) return {};
  if (typeof raw !== 'object') {
    throw new Error('showOpenDialog: opts must be an object');
  }
  const r = raw as ShowOpenDialogOptions;
  const properties = Array.isArray(r.properties)
    ? r.properties.filter(
        (p): p is 'openFile' | 'openDirectory' | 'multiSelections' =>
          typeof p === 'string' && ALLOWED_OPEN_PROPS.has(p),
      )
    : undefined;
  return {
    properties,
    filters: Array.isArray(r.filters) ? r.filters : undefined,
    defaultPath: typeof r.defaultPath === 'string' ? r.defaultPath : undefined,
  };
}

function sanitizeSaveOpts(raw: unknown): SaveDialogOptions {
  if (raw === undefined || raw === null) return {};
  if (typeof raw !== 'object') {
    throw new Error('showSaveDialog: opts must be an object');
  }
  const r = raw as ShowSaveDialogOptions;
  return {
    filters: Array.isArray(r.filters) ? r.filters : undefined,
    defaultPath: typeof r.defaultPath === 'string' ? r.defaultPath : undefined,
  };
}

export function registerDialogHandlers(
  getMainWindow: () => BrowserWindow | null,
): void {
  ipcMain.handle(
    IPC_CHANNELS.dialogShowOpen,
    async (_event, rawOpts: unknown): Promise<ShowOpenDialogResult> => {
      const opts = sanitizeOpenOpts(rawOpts);
      const window = getMainWindow();
      const result = window
        ? await dialog.showOpenDialog(window, opts)
        : await dialog.showOpenDialog(opts);
      return {
        canceled: result.canceled,
        filePaths: Array.isArray(result.filePaths) ? result.filePaths : [],
      };
    },
  );

  ipcMain.handle(
    IPC_CHANNELS.dialogShowSave,
    async (_event, rawOpts: unknown): Promise<ShowSaveDialogResult> => {
      const opts = sanitizeSaveOpts(rawOpts);
      const window = getMainWindow();
      const result = window
        ? await dialog.showSaveDialog(window, opts)
        : await dialog.showSaveDialog(opts);
      return {
        canceled: result.canceled,
        filePath: typeof result.filePath === 'string' ? result.filePath : null,
      };
    },
  );
}
