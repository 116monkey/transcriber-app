import { app, BrowserWindow } from 'electron';
import * as path from 'node:path';
import { BackendSupervisor } from './backend-supervisor';
import { registerDialogHandlers } from './ipc/dialogs';
import { registerIpcHandlers } from './ipc/health';
import { TrayController, type IconState } from './tray';
import { IPC_CHANNELS } from './types';
import type { BackendStatus } from './types';

const DEV_URL = 'http://localhost:5173';
const DEV_LOAD_RETRY_MS = 500;
const DEV_LOAD_RETRY_LIMIT = 60; // up to ~30s of Vite warm-up

const projectRoot = path.resolve(__dirname, '..', '..');

// Hardcoded mirror of backend-supervisor.ts:7 and tray.ts:8. If the
// backend port ever moves, all three literals must move together.
// Centralizing into a shared config is intentionally deferred until
// Phase 8 (when packaging will rethink path/URL resolution anyway).
const BACKEND_BASE = 'http://127.0.0.1:8765';

const POST_START_TIMEOUT_MS = 10_000;
const POST_STOP_TIMEOUT_MS = 15_000;

const supervisor = new BackendSupervisor({
  projectRoot,
  pythonPathOverride: process.env.TRANSCRIBER_PYTHON,
});

let mainWindow: BrowserWindow | null = null;
let tray: TrayController | null = null;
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

interface PostFailure {
  /** HTTP status, or 0 for transport/timeout/parse failures. */
  status: number;
  /** Human-readable reason (Russian), surfaced in the Notification body. */
  reason: string;
}

async function postRecordingStart(): Promise<PostFailure | null> {
  // Never throws — all error paths land as PostFailure (including
  // transport failures with status=0). This contract lets the caller
  // wrap endOptimistic in a plain try/finally without an outer catch.
  try {
    const res = await fetch(`${BACKEND_BASE}/recording/start`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: 'online_meeting' }),
      signal: AbortSignal.timeout(POST_START_TIMEOUT_MS),
    });
    if (res.ok) return null;
    const parsed = await safeParseJsonResponse(res);
    return {
      status: res.status,
      reason: extractStartFailureReason(parsed, res.status),
    };
  } catch (e) {
    return {
      status: 0,
      reason: `Сеть/таймаут: ${e instanceof Error ? e.message : String(e)}`,
    };
  }
}

async function postRecordingStop(): Promise<PostFailure | null> {
  // Same non-throwing contract as postRecordingStart.
  try {
    const res = await fetch(`${BACKEND_BASE}/recording/stop`, {
      method: 'POST',
      signal: AbortSignal.timeout(POST_STOP_TIMEOUT_MS),
    });
    if (res.ok) return null;
    const parsed = await safeParseJsonResponse(res);
    return {
      status: res.status,
      reason: extractStartFailureReason(parsed, res.status),
    };
  } catch (e) {
    return {
      status: 0,
      reason: `Сеть/таймаут: ${e instanceof Error ? e.message : String(e)}`,
    };
  }
}

async function safeParseJsonResponse(res: Response): Promise<unknown> {
  try {
    const text = await res.text();
    if (text.length === 0) return null;
    try {
      return JSON.parse(text);
    } catch {
      return text;
    }
  } catch {
    return null;
  }
}

function extractStartFailureReason(parsed: unknown, status: number): string {
  // FastAPI HTTPException body shape: { detail: { error, message?, raw_status? } }
  // (see backend/api/recording.py:185-247). Prefer the human-ish
  // .message field; fall back to the machine token in .error; finally
  // fall back to the HTTP status itself if the body is unparseable.
  if (parsed !== null && typeof parsed === 'object' && 'detail' in parsed) {
    const d = (parsed as { detail: unknown }).detail;
    if (d !== null && typeof d === 'object') {
      const m = (d as { message?: unknown }).message;
      if (typeof m === 'string' && m.length > 0) return m;
      const e = (d as { error?: unknown }).error;
      if (typeof e === 'string' && e.length > 0) return e;
    }
    if (typeof d === 'string' && d.length > 0) return d;
  }
  return `HTTP ${status}`;
}

async function handleTrayClick(currentIcon: IconState): Promise<void> {
  if (currentIcon === 'unknown') {
    // Recovery (re-poke supervisor when backend is unreachable) is
    // deliberately deferred to #3 alongside the graceful-teardown work.
    console.warn('[tray] left-click ignored: backend status unknown');
    return;
  }
  if (tray === null) return;

  if (currentIcon === 'idle') {
    const token = tray.beginOptimistic('recording');
    try {
      const fail = await postRecordingStart();
      if (fail !== null) {
        // Immediate visual revert — don't wait for the next 2s poll
        // (per #2 plan, item 3 non-negotiable).
        tray.setIconState('idle');
        tray.maybeNotifyRecordingFailure(
          'Не удалось начать запись',
          fail.reason,
        );
      }
      // Success: leave icon at 'recording'; reconciler will reaffirm.
    } finally {
      // Guarantees the lease is released even if some unexpected throw
      // escapes the try block. postRecordingStart's contract makes
      // this defence-in-depth, not load-bearing.
      tray.endOptimistic(token);
    }
    return;
  }

  // currentIcon === 'recording' — fallthrough.
  const token = tray.beginOptimistic('idle');
  try {
    const fail = await postRecordingStop();
    if (fail !== null) {
      // Stop-failure: revert visual to 'recording'. No notification —
      // per owner spec, notifications surface START failures only.
      // Reconciler will correct within ≤2s if backend is in fact idle.
      tray.setIconState('recording');
      console.warn('[tray] stop failed:', fail.status, fail.reason);
    }
  } finally {
    tray.endOptimistic(token);
  }
}

app.whenReady().then(async () => {
  registerIpcHandlers(supervisor);
  registerDialogHandlers(() => mainWindow);
  void supervisor.start();

  // assetsDir resolves to <repo>/assets/tray in dev (projectRoot is the
  // repo root via path.resolve(__dirname, '..', '..') — same binding the
  // supervisor uses for backend/main.py and the .venv).
  // TODO(phase-8): in packaged builds, assets live under
  // process.resourcesPath (or app.getAppPath()'s neighbouring resources
  // dir, depending on electron-builder layout). Revisit alongside the
  // existing TODO(phase-8) markers in backend-supervisor.ts.
  tray = new TrayController({
    assetsDir: path.join(projectRoot, 'assets', 'tray'),
    onLeftClick: (currentIcon) => {
      // Fire-and-forget: Electron's emitter doesn't await. `void`
      // silences unhandled-rejection warnings; handleTrayClick is
      // try/finally-wrapped and the POST helpers are non-throwing,
      // so a rejection isn't expected anyway.
      void handleTrayClick(currentIcon);
    },
  });
  tray.init();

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
  // TODO(phase-7.5 #3): this chain will be repackaged for the
  // graceful-recording-stop teardown (GET /recording/status →
  // POST /recording/stop if active → settle → supervisor.stop +
  // globalShortcut.unregisterAll + tray.destroy). For #1, tray cleanup
  // sits inside the existing finally to keep the diff atomic.
  void supervisor.stop().finally(() => {
    tray?.destroy();
    app.quit();
  });
});
