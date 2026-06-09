import { spawn, type ChildProcess } from 'node:child_process';
import { EventEmitter } from 'node:events';
import * as fs from 'node:fs';
import * as path from 'node:path';
import type { BackendState, BackendStatus } from './types';

const HEALTH_URL = 'http://127.0.0.1:8765/health';
const HEALTH_POLL_MS = 500;
const HEALTH_REQ_TIMEOUT_MS = 1000;
const OVERALL_STARTUP_TIMEOUT_MS = 30_000;
const SIGTERM_GRACE_MS = 5_000;
const MAX_AUTO_RETRIES = 1;

export interface BackendSupervisorOptions {
  projectRoot: string;
  pythonPathOverride?: string;
  // When isPackaged===true, the supervisor runs the PyInstaller binary
  // at <resourcesPath>/backend/TranscriberBackend instead of
  // `python backend/main.py`, sets FFMPEG_PATH to
  // <resourcesPath>/ffmpeg/ffmpeg (consumed by backend's
  // ffmpeg_resolver), and writes the electron-side log to
  // <userDataPath>/logs/electron-backend.log. All three fields are
  // ignored when isPackaged is false / undefined.
  isPackaged?: boolean;
  resourcesPath?: string;
  userDataPath?: string;
}

type Phase = 'idle' | 'starting' | 'running';

export interface BackendSupervisor {
  on(event: 'status', listener: (status: BackendStatus) => void): this;
  off(event: 'status', listener: (status: BackendStatus) => void): this;
  emit(event: 'status', status: BackendStatus): boolean;
}

export class BackendSupervisor extends EventEmitter {
  private readonly projectRoot: string;
  private readonly pythonPathOverride: string | undefined;
  private readonly isPackaged: boolean;
  private readonly resourcesPath: string | undefined;
  private readonly userDataPath: string | undefined;

  private state: BackendState = 'starting';
  private lastError: string | null = null;
  private retryCount = 0;
  private child: ChildProcess | null = null;

  private healthIntervalId: NodeJS.Timeout | null = null;
  private overallTimeoutId: NodeJS.Timeout | null = null;
  private logStream: fs.WriteStream | null = null;

  private phase: Phase = 'idle';
  private stopping = false;
  private currentSession = 0;
  private wasHealthyInCurrentSession = false;

  constructor(options: BackendSupervisorOptions) {
    super();
    this.projectRoot = options.projectRoot;
    this.pythonPathOverride = options.pythonPathOverride;
    this.isPackaged = options.isPackaged === true;
    this.resourcesPath = options.resourcesPath;
    this.userDataPath = options.userDataPath;
  }

  getStatus(): BackendStatus {
    return {
      state: this.state,
      last_error: this.lastError,
      retry_count: this.retryCount,
      child_pid: this.child?.pid ?? null,
    };
  }

  async start(): Promise<BackendStatus> {
    if (this.phase !== 'idle') {
      return this.getStatus();
    }
    this.retryCount = 0;
    this.lastError = null;
    this.stopping = false;
    this._spawnAndWatch();
    return this.getStatus();
  }

  async stop(): Promise<void> {
    this.stopping = true;
    this._clearTimers();
    this.currentSession += 1;

    const child = this.child;
    this.child = null;

    if (!child || child.exitCode !== null || child.killed) {
      this._closeLogStream();
      this.phase = 'idle';
      return;
    }

    await new Promise<void>((resolve) => {
      let killed = false;
      const timeoutId = setTimeout(() => {
        if (!killed && child.exitCode === null) {
          killed = true;
          child.kill('SIGKILL');
        }
      }, SIGTERM_GRACE_MS);

      child.once('exit', () => {
        clearTimeout(timeoutId);
        resolve();
      });

      child.kill('SIGTERM');
    });

    this._closeLogStream();
    this.phase = 'idle';
  }

  private _spawnAndWatch(): void {
    this.phase = 'starting';
    this.currentSession += 1;
    this.wasHealthyInCurrentSession = false;
    this._setState('starting');

    let cmd: string;
    let args: string[];
    let env: NodeJS.ProcessEnv;
    let cwd: string;
    try {
      const spec = this._resolveSpawnSpec();
      cmd = spec.cmd;
      args = spec.args;
      env = spec.env;
      cwd = spec.cwd;
    } catch (err) {
      this._fail(err instanceof Error ? err.message : String(err));
      return;
    }

    this._ensureLogStream();

    const child = spawn(cmd, args, {
      cwd,
      env,
      stdio: ['ignore', 'pipe', 'pipe'],
    });

    this.child = child;

    if (this.logStream) {
      const header =
        `\n--- backend spawn pid=${child.pid ?? '?'} ts=${new Date().toISOString()} ` +
        `session=${this.currentSession} ---\n`;
      this.logStream.write(header);
      child.stdout?.pipe(this.logStream, { end: false });
      child.stderr?.pipe(this.logStream, { end: false });
    }

    child.on('exit', (code, signal) => {
      if (this.stopping) return;
      if (this.child !== child) return;
      this._fail(`backend process exited (code=${code}, signal=${signal})`);
    });

    child.on('error', (err) => {
      if (this.stopping) return;
      if (this.child !== child) return;
      this._fail(`spawn error: ${err.message}`);
    });

    this._startHealthcheckLoop();
    this._startOverallTimeout();

    this._emitStatus();
  }

  private _startHealthcheckLoop(): void {
    this._clearHealthInterval();
    this.healthIntervalId = setInterval(() => {
      void this._pingHealth();
    }, HEALTH_POLL_MS);
  }

  private async _pingHealth(): Promise<void> {
    const mySession = this.currentSession;
    try {
      const res = await fetch(HEALTH_URL, {
        signal: AbortSignal.timeout(HEALTH_REQ_TIMEOUT_MS),
      });
      if (mySession !== this.currentSession) return;
      if (!res.ok) return;
      const body = (await res.json()) as { status?: string };
      if (mySession !== this.currentSession) return;
      if (body.status === 'ok') {
        this._becomeHealthy();
      }
    } catch {
      // backend not up yet — keep polling until overall timeout fires
    }
  }

  private _becomeHealthy(): void {
    if (this.phase !== 'starting') return;
    if (this.state === 'healthy') return;
    this._clearTimers();
    this.phase = 'running';
    this.lastError = null;
    this.wasHealthyInCurrentSession = true;
    // Reset retry budget on success: a later runtime crash will route to
    // final failed (not auto-retry), and the user's UI Retry button starts
    // fresh rather than acting as a "third chance".
    this.retryCount = 0;
    this._setState('healthy');
  }

  private _startOverallTimeout(): void {
    this._clearOverallTimeout();
    this.overallTimeoutId = setTimeout(() => {
      if (this.state === 'healthy') return;
      this._fail(
        `backend did not report healthy within ${OVERALL_STARTUP_TIMEOUT_MS / 1000}s`,
      );
    }, OVERALL_STARTUP_TIMEOUT_MS);
  }

  private _fail(reason: string): void {
    this._clearTimers();
    this.currentSession += 1;
    this.lastError = reason;
    this.phase = 'idle';

    const child = this.child;
    this.child = null;
    if (child && child.exitCode === null && !child.killed) {
      child.removeAllListeners();
      child.kill('SIGKILL');
    }

    // Runtime crash (post-healthy) goes straight to failed — no silent
    // auto-retry. Reason: backend dying after a successful startup is a
    // symptom of a real problem (backend bug, CoreAudio race, OOM) and
    // hiding it behind a respawn would leave any in-flight job in a
    // non-deterministic state. Surface it loudly; user clicks Retry.
    // retryCount was reset to 0 on _becomeHealthy, so the user's manual
    // Retry starts with a fresh auto-retry budget.
    if (this.wasHealthyInCurrentSession) {
      this._setState('failed');
      return;
    }

    if (this.retryCount < MAX_AUTO_RETRIES && !this.stopping) {
      this.retryCount += 1;
      this._setState('starting');
      setImmediate(() => {
        if (this.stopping) return;
        this._spawnAndWatch();
      });
      return;
    }

    this._setState('failed');
  }

  private _setState(next: BackendState): void {
    this.state = next;
    this._emitStatus();
  }

  private _emitStatus(): void {
    this.emit('status', this.getStatus());
  }

  private _clearTimers(): void {
    this._clearHealthInterval();
    this._clearOverallTimeout();
  }

  private _clearHealthInterval(): void {
    if (this.healthIntervalId !== null) {
      clearInterval(this.healthIntervalId);
      this.healthIntervalId = null;
    }
  }

  private _clearOverallTimeout(): void {
    if (this.overallTimeoutId !== null) {
      clearTimeout(this.overallTimeoutId);
      this.overallTimeoutId = null;
    }
  }

  private _resolveSpawnSpec(): {
    cmd: string;
    args: string[];
    env: NodeJS.ProcessEnv;
    cwd: string;
  } {
    // Packaged: spawn the PyInstaller onedir binary directly. There is
    // no python interpreter and no backend/main.py inside the .app —
    // those don't exist in the bundle. FFMPEG_PATH points at the
    // bundled LGPL ffmpeg; the backend's ffmpeg_resolver picks it up
    // and propagates it through QueueManager / FfmpegPreprocessor.
    if (this.isPackaged) {
      if (!this.resourcesPath) {
        throw new Error(
          'backend supervisor: packaged mode requires resourcesPath',
        );
      }
      const backendBin = path.join(
        this.resourcesPath,
        'backend',
        'TranscriberBackend',
      );
      if (!fs.existsSync(backendBin)) {
        throw new Error(`backend binary not found at ${backendBin}`);
      }
      const ffmpegBin = path.join(this.resourcesPath, 'ffmpeg', 'ffmpeg');
      return {
        cmd: backendBin,
        args: [],
        env: {
          ...process.env,
          PYTHONUNBUFFERED: '1',
          FFMPEG_PATH: ffmpegBin,
        },
        // projectRoot in packaged mode is asar-internal
        // (Resources/app.asar) — not a real directory on disk.
        // asar's path-patch covers Node/Electron, NOT third-party
        // native execs, so chdir into app.asar from spawn() fails
        // ENOTDIR and the backend never starts. resourcesPath is the
        // real Contents/Resources dir; backend doesn't depend on cwd
        // for its data (storage.* resolves to Application Support).
        cwd: this.resourcesPath,
      };
    }

    // Dev: original behaviour — .venv python + backend/main.py.
    const pythonPath =
      this.pythonPathOverride && this.pythonPathOverride.length > 0
        ? this.pythonPathOverride
        : path.join(this.projectRoot, '.venv', 'bin', 'python');
    if (!fs.existsSync(pythonPath)) {
      throw new Error(
        `python interpreter not found at ${pythonPath} ` +
          `(set TRANSCRIBER_PYTHON to override)`,
      );
    }
    const backendScript = path.join(this.projectRoot, 'backend', 'main.py');
    return {
      cmd: pythonPath,
      args: ['-u', backendScript],
      env: { ...process.env, PYTHONUNBUFFERED: '1' },
      cwd: this.projectRoot,
    };
  }

  private _ensureLogStream(): void {
    if (this.logStream) return;
    // Packaged: projectRoot points inside app.asar (read-only); logs
    // must go to userData. Dev: keep repo-local logs/ for convenience.
    const logsDir =
      this.isPackaged && this.userDataPath
        ? path.join(this.userDataPath, 'logs')
        : path.join(this.projectRoot, 'logs');
    fs.mkdirSync(logsDir, { recursive: true });
    const logPath = path.join(logsDir, 'electron-backend.log');
    this.logStream = fs.createWriteStream(logPath, { flags: 'a' });
  }

  private _closeLogStream(): void {
    if (this.logStream) {
      this.logStream.end();
      this.logStream = null;
    }
  }
}
