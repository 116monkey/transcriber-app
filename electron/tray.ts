import { Tray, nativeImage, type NativeImage } from 'electron';
import * as path from 'node:path';

// Hardcoded mirror of backend-supervisor.ts:7. If the backend port ever
// moves, both literals must move together. Centralizing into a shared
// config is intentionally deferred — Phase 8 (packaging) will rethink
// path resolution anyway and is a better moment to unify.
const BACKEND_BASE = 'http://127.0.0.1:8765';
const POLL_INTERVAL_MS = 2000;
const FETCH_TIMEOUT_MS = 1500;

export type IconState = 'idle' | 'recording' | 'unknown';

export interface TrayControllerOptions {
  /** Absolute path to the directory holding tray PNGs:
   *  idle.png / idle@2x.png / recording.png / recording@2x.png.
   *  Electron's createFromPath picks up the @2x file automatically when
   *  the @1x path is given (HiDPI naming convention). */
  assetsDir: string;
}

interface RecordingStatusPartial {
  state: 'idle' | 'setting_up' | 'recording' | 'stopping' | 'failed';
}

export class TrayController {
  private tray: Tray | null = null;
  private idleImage: NativeImage | null = null;
  private recordingImage: NativeImage | null = null;
  private currentIcon: IconState = 'unknown';
  private pollHandle: NodeJS.Timeout | null = null;
  private issuedSeq = 0;
  private appliedSeq = 0;
  private destroyed = false;

  constructor(private readonly opts: TrayControllerOptions) {}

  init(): void {
    if (this.destroyed) return;
    if (this.tray !== null) return;

    this.idleImage = nativeImage.createFromPath(
      path.join(this.opts.assetsDir, 'idle.png'),
    );
    this.idleImage.setTemplateImage(true);
    this.recordingImage = nativeImage.createFromPath(
      path.join(this.opts.assetsDir, 'recording.png'),
    );
    this.recordingImage.setTemplateImage(true);

    if (this.idleImage.isEmpty() || this.recordingImage.isEmpty()) {
      // Don't bail — a Tray with an empty image still occupies the
      // menubar slot, and a logged warning is more debuggable than a
      // silent no-op. Recovery: run scripts/make-tray-icons.cjs.
      console.warn(
        '[tray] icon assets missing or unreadable in',
        this.opts.assetsDir,
      );
    }

    // Initial currentIcon='unknown' → drawn with idleImage (see
    // setIconState: 'unknown' and 'idle' share the silhouette by design).
    this.tray = new Tray(this.idleImage);

    this.pollHandle = setInterval(() => {
      void this._poll();
    }, POLL_INTERVAL_MS);

    // Immediate kick so we don't sit in 'unknown' for up to
    // POLL_INTERVAL_MS while waiting for the first tick.
    void this._poll();
  }

  setIconState(next: IconState): void {
    if (this.destroyed) return;
    if (this.tray === null) return;
    if (this.currentIcon === next) return;

    // 'unknown' shares the idle silhouette by design (see #1 plan):
    // a distinct third visual would be a worse UX than visual identity
    // with idle while the backend's truth is genuinely unknown.
    const img =
      next === 'recording' ? this.recordingImage : this.idleImage;
    if (img !== null) {
      this.tray.setImage(img);
    }
    this.currentIcon = next;
  }

  destroy(): void {
    if (this.destroyed) return;
    this.destroyed = true;
    if (this.pollHandle !== null) {
      clearInterval(this.pollHandle);
      this.pollHandle = null;
    }
    if (this.tray !== null) {
      this.tray.destroy();
      this.tray = null;
    }
    this.idleImage = null;
    this.recordingImage = null;
  }

  private async _poll(): Promise<void> {
    if (this.destroyed) return;
    const mySeq = ++this.issuedSeq;
    let status: RecordingStatusPartial | null = null;
    try {
      const res = await fetch(`${BACKEND_BASE}/recording/status`, {
        signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
      });
      if (res.ok) {
        status = (await res.json()) as RecordingStatusPartial;
      }
    } catch {
      // Network down / backend not up / timeout — status stays null,
      // _applyServerState maps null → 'unknown'. No exponential backoff;
      // recovery is automatic when the backend returns.
    }
    if (this.destroyed) return;
    if (mySeq <= this.appliedSeq) return; // out-of-order — drop
    this.appliedSeq = mySeq;
    this._applyServerState(status);
  }

  private _applyServerState(s: RecordingStatusPartial | null): void {
    let next: IconState;
    if (s === null) {
      next = 'unknown';
    } else if (
      s.state === 'setting_up' ||
      s.state === 'recording' ||
      s.state === 'stopping'
    ) {
      next = 'recording';
    } else {
      // 'idle' | 'failed' → idle. Surfacing 'failed' as a user-visible
      // notification is wired in #2 (with dedup against the HTTP-error
      // notification site).
      next = 'idle';
    }
    this.setIconState(next);
  }
}
