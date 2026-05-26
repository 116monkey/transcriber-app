import { app, BrowserWindow } from 'electron';
import * as path from 'node:path';
import { BackendSupervisor } from './backend-supervisor';
import { registerDialogHandlers } from './ipc/dialogs';
import { registerIpcHandlers } from './ipc/health';
import { IPC_CHANNELS } from './types';
import type { BackendStatus } from './types';

const DEV_URL = 'http://localhost:5173';
const DEV_LOAD_RETRY_MS = 500;
const DEV_LOAD_RETRY_LIMIT = 60; // up to ~30s of Vite warm-up

const projectRoot = path.resolve(__dirname, '..', '..');

const supervisor = new BackendSupervisor({
  projectRoot,
  tapTrace: process.env.TAP_TRACE === '1',
  pythonPathOverride: process.env.TRANSCRIBER_PYTHON,
});

let mainWindow: BrowserWindow | null = null;
let cleanShutdownStarted = false;

supervisor.on('status', (status: BackendStatus) => {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send(IPC_CHANNELS.backendStatusChanged, status);
  }
});

async function loadDevUrlWithRetry(window: BrowserWindow): Promise<void> {
  for (let attempt = 1; attempt <= DEV_LOAD_RETRY_LIMIT; attempt++) {
    try {
      await window.loadURL(DEV_URL);
      return;
    } catch (err) {
      if (attempt === DEV_LOAD_RETRY_LIMIT) {
        throw err;
      }
      await new Promise((resolve) => setTimeout(resolve, DEV_LOAD_RETRY_MS));
    }
  }
}

async function createWindow(): Promise<void> {
  const window = new BrowserWindow({
    width: 900,
    height: 600,
    backgroundColor: '#1e1e1e',
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      // sandbox: false required for relative require() in preload (types.ts shared
      // with main). Safe with contextIsolation: true + contextBridge whitelist.
      // Phase 8 packaging will revisit with bundled preload (esbuild).
      sandbox: false,
    },
  });

  window.on('closed', () => {
    if (mainWindow === window) {
      mainWindow = null;
    }
  });

  mainWindow = window;

  if (!app.isPackaged) {
    await loadDevUrlWithRetry(window);
    window.webContents.openDevTools({ mode: 'detach' });
  } else {
    // TODO(phase-8): load renderer index.html from packaged extraResources path.
    const rendererIndex = path.join(
      __dirname,
      '..',
      '..',
      'renderer',
      'dist',
      'index.html',
    );
    await window.loadFile(rendererIndex);
  }
}

app.whenReady().then(async () => {
  registerIpcHandlers(supervisor);
  registerDialogHandlers(() => mainWindow);
  void supervisor.start();
  await createWindow();

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      void createWindow();
    }
  });
});

app.on('window-all-closed', () => {
  // macOS convention: stay alive when all windows close. Supervisor keeps
  // running until the user explicitly quits (handled in before-quit).
  if (process.platform !== 'darwin') {
    app.quit();
  }
});

app.on('before-quit', (event) => {
  if (cleanShutdownStarted) return;
  cleanShutdownStarted = true;
  event.preventDefault();

  // Critical: SIGTERM + 5s grace + SIGKILL inside supervisor.stop().
  // Without this, the Python backend may not clean up CoreAudio
  // aggregates and leaves them as phantoms (backend cleans them on
  // next start, but leaving them is sloppy and surprising).
  void supervisor.stop().finally(() => {
    app.quit();
  });
});
