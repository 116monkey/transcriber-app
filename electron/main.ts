import { app, BrowserWindow } from 'electron';
import * as path from 'node:path';
import { registerIpcHandlers } from './ipc/health';

const DEV_URL = 'http://localhost:5173';
const DEV_LOAD_RETRY_MS = 500;
const DEV_LOAD_RETRY_LIMIT = 60; // up to ~30s of Vite warm-up

let mainWindow: BrowserWindow | null = null;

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
  registerIpcHandlers();

  // TODO(phase-5 #4): instantiate BackendSupervisor here, subscribe to status
  //                   transitions, and broadcast over IPC_CHANNELS.backendStatusChanged.
  await createWindow();

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      void createWindow();
    }
  });
});

app.on('window-all-closed', () => {
  // macOS convention: app stays alive when all windows close. Supervisor keeps
  // running until the user explicitly quits (handled in before-quit).
  if (process.platform !== 'darwin') {
    app.quit();
  }
});

app.on('before-quit', () => {
  // TODO(phase-5 #4): await supervisor.stop() — SIGTERM, 5s grace, then SIGKILL.
  //                   Critical: without clean shutdown the Python backend may
  //                   leave CoreAudio phantom aggregates. Backend cleans them
  //                   on next start, but leaving them is sloppy.
});
