import { Menu, Notification, Tray, nativeImage, type NativeImage } from 'electron';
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

  /** Fires on the tray's native 'click' event (left-click on macOS).
   *  Receives the icon state AS CURRENTLY PAINTED — which may be an
   *  in-flight optimistic state, not necessarily backend truth. The
   *  implementer branches on this value and orchestrates POSTs /
   *  optimistic transitions via beginOptimistic / endOptimistic. */
  onLeftClick: (currentIcon: IconState) => void;

  /** Right-click → context menu → "Открыть приложение". Caller is
   *  expected to (re)create the main window if it has been closed. */
  onShowApp: () => void;

  /** Right-click → context menu → "Выход". Caller is expected to
   *  invoke app.quit() so the existing before-quit shutdown chain
   *  runs (graceful recording-stop, supervisor SIGTERM, tray.destroy). */
  onQuit: () => void;
}

interface RecordingStatusPartial {
  state: 'idle' | 'setting_up' | 'recording' | 'stopping' | 'failed';
  error: string | null;
}

export class TrayController {
  private tray: Tray | null = null;
  private idleImage: NativeImage | null = null;
  private recordingImage: NativeImage | null = null;
  private currentIcon: IconState = 'unknown';
  private pollHandle: NodeJS.Timeout | null = null;
  private issuedSeq = 0;
  private appliedSeq = 0;

  // Optimistic paint lease. While `optimisticToken !== null`, the
  // reconciler in _applyServerState suppresses its paint so the
  // click's optimistic icon survives a poll that races the in-flight
  // POST. optimisticGen is the monotonic source; tokens are handed
  // back to the caller (main.ts) which closes the lease via
  // endOptimistic. Intentionally orthogonal to issuedSeq/appliedSeq:
  // those guard poll-vs-poll ordering; this guards click-vs-poll.
  private optimisticToken: number | null = null;
  private optimisticGen = 0;

  // Dedup sentinel for recording-failure notifications. Set by either
  // notification site (HTTP non-2xx via main → maybeNotifyRecordingFailure,
  // or the reconciler observing backend state='failed'). Reset when
  // the reconciler sees ANY non-'failed' status, so a fresh failure on
  // a later attempt can be surfaced.
  private failedAlreadyNotified = false;
  private destroyed = false;

  // Right-click context menu. Built once in init() and reused — the
  // template doesn't depend on runtime state. We intentionally do NOT
  // wire this through setContextMenu (see the 'click' comment in init):
  // setContextMenu would intercept left-click on macOS too.
  private contextMenu: Menu | null = null;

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

    this.tray.on('click', () => {
      // Left-click on macOS. We deliberately do NOT call setContextMenu
      // — that would intercept the left-click and open the menu, which
      // is wired separately for right-click below via popUpContextMenu.
      if (this.destroyed) return;
      this.opts.onLeftClick(this.currentIcon);
    });

    this.contextMenu = Menu.buildFromTemplate([
      { label: 'Открыть приложение', click: () => this.opts.onShowApp() },
      { type: 'separator' },
      { label: 'Выход', click: () => this.opts.onQuit() },
    ]);

    this.tray.on('right-click', () => {
      // Explicit popUp on the right-click event keeps left-click free
      // for the start/stop action. setContextMenu would steal both.
      if (this.destroyed) return;
      if (this.tray === null || this.contextMenu === null) return;
      this.tray.popUpContextMenu(this.contextMenu);
    });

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

  getCurrentIcon(): IconState {
    return this.currentIcon;
  }

  /** Acquire an optimistic paint lease: paint `next` immediately AND
   *  suppress reconciler paints until endOptimistic(token) is called.
   *  Returns a monotonic token. A later beginOptimistic supersedes
   *  outstanding tokens — endOptimistic with a superseded token is a
   *  no-op, so a rapid double-click can't release the newer lease. */
  beginOptimistic(next: IconState): number {
    const token = ++this.optimisticGen;
    this.optimisticToken = token;
    // setIconState bypasses the optimistic gate — main holds the lease
    // and is allowed to repaint inside it (e.g. on failure revert).
    this.setIconState(next);
    return token;
  }

  /** Release the optimistic lease iff `token` is still active.
   *  No-op for superseded tokens (the newer lease keeps suppression). */
  endOptimistic(token: number): void {
    if (this.optimisticToken === token) {
      this.optimisticToken = null;
    }
  }

  /** Fire a native Notification iff one hasn't already been fired for
   *  the current failure window. Dedup sentinel is reset by the
   *  reconciler when backend state leaves 'failed'. Caller supplies
   *  the title (different text for HTTP-failed-start vs poll-observed
   *  runtime-failure) and the human-readable body. */
  maybeNotifyRecordingFailure(title: string, body: string): void {
    if (this.destroyed) return;
    if (this.failedAlreadyNotified) return;
    this.failedAlreadyNotified = true;
    new Notification({ title, body }).show();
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
    this.contextMenu = null;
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
    // Notification handling and sentinel reset live OUTSIDE the
    // optimistic paint gate below: a 'failed' status surfaced via the
    // poll must still be reported to the user even if an in-flight
    // optimistic transition is holding the icon's paint.
    if (s !== null) {
      if (s.state === 'failed') {
        this.maybeNotifyRecordingFailure(
          'Запись завершилась ошибкой',
          s.error ?? 'Неизвестная ошибка',
        );
      } else {
        this.failedAlreadyNotified = false;
      }
    }

    // Paint gate. seq tracking in _poll is unaffected: appliedSeq was
    // already updated before this method was called, so subsequent
    // out-of-order polls still drop on the existing guard.
    if (this.optimisticToken !== null) return;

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
      // 'idle' | 'failed' → idle silhouette. Surfacing 'failed' as a
      // user-visible notification happens above in this method, before
      // the optimistic gate.
      next = 'idle';
    }
    this.setIconState(next);
  }
}
