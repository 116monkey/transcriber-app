import { app, BrowserWindow, globalShortcut } from 'electron';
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

// In dev, __dirname is <repo>/dist/electron, so projectRoot is the repo
// root. In packaged builds, __dirname lives inside app.asar/dist/electron
// and projectRoot is asar-internal — useful only for the dev path. All
// packaged resource lookups go through process.resourcesPath instead.
const projectRoot = path.resolve(__dirname, '..', '..');

// Hardcoded mirror of backend-supervisor.ts:7 and tray.ts:8. If the
// backend port ever moves, all three literals must move together.
// Centralizing into a shared config is intentionally deferred until
// Phase 8 (when packaging will rethink path/URL resolution anyway).
const BACKEND_BASE = 'http://127.0.0.1:8765';

const POST_START_TIMEOUT_MS = 10_000;
const POST_STOP_TIMEOUT_MS = 15_000;

// Wall-clock budget for the graceful recording-stop step inside
// before-quit. Covers POST /recording/stop AND the poll-until-terminal
// loop under a SINGLE AbortController, so one stuck call can't blow
// the total budget. Sits BEFORE the supervisor's own 5s SIGTERM grace
// (see backend-supervisor.ts:11) — the two run sequentially, worst-case
// end-to-end ≈ 17s before SIGKILL. Deliberately NOT reusing
// POST_STOP_TIMEOUT_MS (15s would itself bust this 12s budget).
const GRACEFUL_STOP_DEADLINE_MS = 12_000;
const SHUTDOWN_STATUS_FETCH_MS = 1_500;
// POST /recording/stop is `async def` (backend/api/recording.py:267) and
// internally does `await asyncio.to_thread(recorder.stop)` for ~2s
// (consumer.join + writer.close). A 1500ms cap would client-disconnect
// while the threadpool work is still running — to_thread itself isn't
// interrupted (sync work in a thread can't be cancelled from asyncio),
// but the wrapping coroutine would get CancelledError on its next
// await. Raising the cap to 3000ms keeps the request alive past the
// recorder's settle, so the endpoint completes cleanly on the server.
const SHUTDOWN_STOP_POST_MS = 3_000;
const SHUTDOWN_POLL_INTERVAL_MS = 250;

// Global toggle hotkey runs the same path as tray left-click. Fallback
// exists because globalShortcut.register can silently fail (returns
// false or isRegistered === false) when another app holds the chord.
const SHORTCUT_PRIMARY = 'Control+Command+R';
const SHORTCUT_FALLBACK = 'Control+Command+0';

type ShutdownStatus = {
  state: 'idle' | 'setting_up' | 'recording' | 'stopping' | 'failed';
};

const supervisor = new BackendSupervisor({
  projectRoot,
  pythonPathOverride: process.env.TRANSCRIBER_PYTHON,
  isPackaged: app.isPackaged,
  resourcesPath: process.resourcesPath,
  userDataPath: app.getPath('userData'),
});

let mainWindow: BrowserWindow | null = null;
let tray: TrayController | null = null;
// Two flags, not one. cleanShutdownStarted gates the first user-quit
// from kicking off runShutdown a second time. shutdownComplete lets
// the FINAL programmatic app.quit() at the end of runShutdown pass
// through before-quit unhindered. Without the second flag, a
// reentrant user Cmd+Q during graceful-stop would either restart the
// chain (one flag, no preventDefault → Electron quits immediately,
// killing the WAV write mid-flight) or get rejected on a path the
// final quit also takes (no way to tell them apart).
let cleanShutdownStarted = false;
let shutdownComplete = false;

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
    // electron-builder copies renderer/dist into extraResources/renderer
    // (see package.json -> build.extraResources). process.resourcesPath
    // is the canonical Electron API for that location — app.getPath
    // doesn't expose a 'resources' key in stable Electron.
    const rendererIndex = path.join(
      process.resourcesPath,
      'renderer',
      'index.html',
    );
    await window.loadFile(rendererIndex);
  }
}

async function showMainWindow(): Promise<void> {
  // Reused by app.on('activate') (dock-click) and by the tray
  // context-menu "Открыть приложение" item. On macOS the window may
  // have been closed (Cmd+W) while the app stayed alive; in that case
  // we must RECREATE it, not just call show() on a null/destroyed ref.
  if (mainWindow === null || mainWindow.isDestroyed()) {
    await createWindow();
    return;
  }
  mainWindow.show();
  mainWindow.focus();
}

async function fetchRecordingStatus(
  deadlineSignal: AbortSignal,
): Promise<ShutdownStatus | null> {
  // Combined signal: per-request 1500ms cap AND the shared graceful-stop
  // deadline. The per-request cap matters in the poll loop too — one
  // stuck GET in the middle of a series would otherwise eat the rest of
  // the 12s budget without any further attempts. Returns null on any
  // failure (transport / non-2xx / abort) so callers can branch.
  try {
    const signal = AbortSignal.any([
      deadlineSignal,
      AbortSignal.timeout(SHUTDOWN_STATUS_FETCH_MS),
    ]);
    const res = await fetch(`${BACKEND_BASE}/recording/status`, { signal });
    if (!res.ok) return null;
    return (await res.json()) as ShutdownStatus;
  } catch {
    return null;
  }
}

async function postRecordingStopForShutdown(
  deadlineSignal: AbortSignal,
): Promise<void> {
  // Best-effort. The poll loop is the source of truth for "did the
  // recorder settle into idle/failed"; the POST's response code is
  // ignored. 409 (already stopping), 500 (internal), network — all
  // collapse to the same next step: poll until terminal or deadline.
  // Deliberately NOT calling postRecordingStop() — its 15s timeout
  // would itself blow the 12s graceful-stop deadline.
  try {
    const signal = AbortSignal.any([
      deadlineSignal,
      AbortSignal.timeout(SHUTDOWN_STOP_POST_MS),
    ]);
    await fetch(`${BACKEND_BASE}/recording/stop`, {
      method: 'POST',
      signal,
    });
  } catch {
    // Intentional — see comment above.
  }
}

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  // Promise resolves on timer OR on abort (resolve, not reject — the
  // loop checks signal.aborted on its next iteration and exits cleanly).
  return new Promise((resolve) => {
    if (signal.aborted) {
      resolve();
      return;
    }
    const onAbort = () => {
      clearTimeout(timer);
      resolve();
    };
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    signal.addEventListener('abort', onAbort, { once: true });
  });
}

async function attemptGracefulStop(deadlineSignal: AbortSignal): Promise<void> {
  // A — initial GET /recording/status.
  const initial = await fetchRecordingStatus(deadlineSignal);
  if (initial === null) {
    // GET unreachable / non-2xx / aborted. We can't drive the recorder
    // through the API; supervisor.stop()'s SIGTERM is the only cleanup
    // we have left. Skip the rest of the graceful-stop step.
    console.warn(
      '[shutdown] /recording/status unreachable, skipping graceful-stop',
    );
    return;
  }
  if (initial.state === 'idle' || initial.state === 'failed') {
    return; // nothing to stop
  }

  // B — recorder is active (setting_up | recording | stopping). Fire
  //     POST stop best-effort, then poll the status until terminal.
  await postRecordingStopForShutdown(deadlineSignal);

  // C — poll-until-terminal under the shared deadline.
  while (!deadlineSignal.aborted) {
    const s = await fetchRecordingStatus(deadlineSignal);
    if (s !== null && (s.state === 'idle' || s.state === 'failed')) {
      return;
    }
    await sleep(SHUTDOWN_POLL_INTERVAL_MS, deadlineSignal);
  }
  console.warn('[shutdown] graceful-stop timed out, forcing shutdown');
}

async function runShutdown(): Promise<void> {
  // Step D (tray + supervisor + app.quit) MUST run on every path —
  // before-quit has already called preventDefault, so without app.quit
  // here the app would hang forever after a successful graceful-stop.
  // The try/finally guarantees that, including catching any
  // unexpected throw from attemptGracefulStop.
  const deadline = new AbortController();
  const deadlineTimer = setTimeout(
    () => deadline.abort(),
    GRACEFUL_STOP_DEADLINE_MS,
  );
  try {
    await attemptGracefulStop(deadline.signal);
  } catch (e) {
    console.warn('[shutdown] graceful-stop threw, forcing shutdown', e);
  } finally {
    clearTimeout(deadlineTimer);
    globalShortcut.unregisterAll();
    // tray.destroy() also clears its 2s reconciliation poll, so the
    // tray won't keep hitting /recording/status while supervisor.stop
    // tears the backend down. Order matters: tray before supervisor.
    tray?.destroy();
    try {
      await supervisor.stop(); // SIGTERM → 5s grace → SIGKILL
    } catch (e) {
      // Same class of bug as the blocker fix above: if stop() rejects
      // and we don't catch, app.quit() never runs and the app hangs.
      console.warn('[shutdown] supervisor.stop threw, forcing quit', e);
    }
    // Flip shutdownComplete BEFORE app.quit() so the re-entrant
    // before-quit on the line below takes the "pass through" branch
    // (no preventDefault) and Electron proceeds with the actual quit.
    shutdownComplete = true;
    app.quit();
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
    // Recovery: re-poke the supervisor. BackendSupervisor.start() is
    // idempotent — no-op when phase ∈ {starting, running}, real respawn
    // when phase === 'idle' (i.e. after _fail). Does not touch
    // recording state; the tray reconciler will flip the icon to
    // idle/recording within ≤2s once the backend is healthy again.
    // .catch (not void): start() can reject if the python interpreter
    // isn't on disk — log it instead of leaking an unhandledRejection.
    supervisor.start().catch((e) => {
      console.warn('[tray] backend respawn failed', e);
    });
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
  // openAsHidden only takes effect in tandem with openAtLogin:true, so
  // with the dev default (openAtLogin:false) this is inert — it just
  // seeds the LoginItem registry for Phase 8 packaging, where the .app
  // bundle will flip openAtLogin on. The read-back + log lets a manual
  // dev run confirm the registry actually accepted the settings.
  app.setLoginItemSettings({ openAtLogin: false, openAsHidden: true });
  const loginSettings = app.getLoginItemSettings();
  console.log('[autostart]', {
    openAtLogin: loginSettings.openAtLogin,
    openAsHidden: loginSettings.openAsHidden,
    wasOpenedAsHidden: loginSettings.wasOpenedAsHidden,
    wasOpenedAtLogin: loginSettings.wasOpenedAtLogin,
  });
  // --hidden is an intentional dev affordance: in dev there is no .app
  // and macOS never sets wasOpenedAsHidden, so the hidden branch would
  // otherwise be untestable. Harmless in prod (never passed).
  const startHidden =
    loginSettings.wasOpenedAsHidden || process.argv.includes('--hidden');
  console.log('[autostart] startHidden:', startHidden);

  registerIpcHandlers(supervisor);
  registerDialogHandlers(() => mainWindow);
  void supervisor.start();

  // dev: <repo>/assets/tray. prod: extraResources copy under
  // process.resourcesPath/assets/tray (see package.json
  // build.extraResources). Without the prod branch the bundled tray
  // would silently render with empty icons.
  const assetsDir = app.isPackaged
    ? path.join(process.resourcesPath, 'assets', 'tray')
    : path.join(projectRoot, 'assets', 'tray');
  tray = new TrayController({
    assetsDir,
    onLeftClick: (currentIcon) => {
      // Fire-and-forget: Electron's emitter doesn't await. `void`
      // silences unhandled-rejection warnings; handleTrayClick is
      // try/finally-wrapped and the POST helpers are non-throwing,
      // so a rejection isn't expected anyway.
      void handleTrayClick(currentIcon);
    },
    onShowApp: () => {
      void showMainWindow();
    },
    onQuit: () => {
      // Funnels into the SAME before-quit path as Cmd+Q. The shutdown
      // chain (graceful recording-stop → tray.destroy → supervisor.stop
      // → app.quit) lives there, never duplicated here.
      app.quit();
    },
  });
  tray.init();

  // Global shortcut: same toggle as tray left-click, runs while the app
  // is in background or window is closed. Two guards: tray===null
  // closes the gap before init / after destroy; cleanShutdownStarted
  // blocks a stray fire between before-quit and the unregisterAll in
  // runShutdown's finally. Silent on failure — handleTrayClick already
  // surfaces start-failure as a Notification.
  const toggleRecording = () => {
    if (tray === null || cleanShutdownStarted) return;
    void handleTrayClick(tray.getCurrentIcon());
  };
  const primaryOk =
    globalShortcut.register(SHORTCUT_PRIMARY, toggleRecording) &&
    globalShortcut.isRegistered(SHORTCUT_PRIMARY);
  if (primaryOk) {
    console.log('[shortcut] registered', SHORTCUT_PRIMARY);
  } else {
    const fallbackOk =
      globalShortcut.register(SHORTCUT_FALLBACK, toggleRecording) &&
      globalShortcut.isRegistered(SHORTCUT_FALLBACK);
    if (fallbackOk) {
      console.log('[shortcut] registered', SHORTCUT_FALLBACK);
    } else {
      console.warn(
        '[shortcut] both chords failed to register:',
        SHORTCUT_PRIMARY,
        SHORTCUT_FALLBACK,
      );
    }
  }

  if (!startHidden) {
    await createWindow();
  } else {
    console.log('[autostart] window skipped');
  }

  app.on('activate', () => {
    // Dock-click on macOS. showMainWindow handles both branches
    // (recreate if closed, focus if hidden) so the tray menu and the
    // dock share one entrypoint.
    void showMainWindow();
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
  // Three call sites land here, in this order:
  // 1) First user-quit (Cmd+Q / tray "Выход" / dock "Quit"):
  //    both flags false → arm cleanShutdownStarted, preventDefault,
  //    kick off runShutdown. Electron's quit is suspended until our
  //    chain finishes.
  // 2) Reentrant user-quit while runShutdown is still in flight
  //    (e.g. double Cmd+Q, second tray "Выход"):
  //    cleanShutdownStarted=true, shutdownComplete=false → MUST hold
  //    the block via preventDefault and return. Without preventDefault
  //    here Electron would quit immediately, killing the WAV write
  //    mid-flight and skipping the rest of supervisor.stop().
  // 3) Final programmatic app.quit() from runShutdown's own finally:
  //    shutdownComplete=true → pass through (no preventDefault),
  //    Electron proceeds with the quit. shutdownComplete is set on
  //    the line immediately before that app.quit(), so user-reentrant
  //    quits during the chain cannot accidentally hit this branch.
  if (shutdownComplete) return;
  if (cleanShutdownStarted) {
    event.preventDefault();
    return;
  }
  cleanShutdownStarted = true;
  event.preventDefault();
  void runShutdown();
});
