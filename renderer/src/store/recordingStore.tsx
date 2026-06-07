import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useReducer,
  useRef,
  type ReactNode,
} from 'react';
import { recordingServer } from '../api/recordingServerClient';
import { BackendError } from '../api/http';
import type {
  ApiRecordingMode,
  RecordingState,
  RecordingStatusResponse,
  StartRecordingResponse,
  StopRecordingResponse,
} from '../types/backend';

/**
 * Recording store — thin client over /recording/*. The backend is the
 * source of truth; this store mirrors GET /recording/status into a
 * `server` slice that is overwritten in full on every poll. Optimistic
 * START_OK / STOP_OK reducers exist only to avoid a UI flicker between
 * the request resolving and the next poll landing — they are
 * reconciled by the next STATUS_SYNC.
 *
 * The store intentionally knows nothing about queueStore or the
 * tab/router state. `stop()` returns the full StopRecordingResponse so
 * the calling component (Recorder.tsx) can hand `job_id` and the tab
 * switch to the queue layer itself — keeping concerns separate.
 *
 * Lifecycle: three independent effects.
 *   1. Mount-immediate poll (one-shot via stable syncStatus dep).
 *   2. Polling timer (1000 ms while server.state ∈ active set,
 *      5000 ms otherwise; recreated on the active↔idle flip).
 *   3. Tick timer (1 Hz Date.now() snapshot for smooth duration
 *      display; mounted only while active, with an immediate first
 *      dispatch so the timer never reads as "0:00" for up to a second).
 *
 * Race defense: every poll claims a monotonic seq; only the highest
 * applied seq is allowed to write. Out-of-order responses from a
 * stalled backend cannot stomp a fresher one.
 */

const POLL_INTERVAL_ACTIVE_MS = 1000;
const POLL_INTERVAL_IDLE_MS = 5000;
const TICK_INTERVAL_MS = 1000;

const ACTIVE_STATES: ReadonlySet<RecordingState> = new Set<RecordingState>([
  'setting_up',
  'recording',
  'stopping',
]);

type InFlight = 'none' | 'starting' | 'stopping';

interface State {
  /** Mirror of GET /recording/status — overwritten in full on every sync. */
  server: RecordingStatusResponse;
  /** True once the first STATUS_SYNC has landed (used by UI to gate Start). */
  serverLoaded: boolean;
  /** Last polling error (kept after a successful prior load so cached
   *  values stay visible; cleared on next successful sync). */
  serverError: string | null;

  /** In-flight start/stop request — gates buttons in Recorder.tsx. */
  inFlight: InFlight;
  /** Last start/stop error (separate from serverError so UI can show them
   *  in different places: lastError near the action button,
   *  serverError near the status pill). */
  lastError: string | null;

  /** Date.now() snapshot, bumped at 1 Hz only while isActive. Used only
   *  to derive `durationSeconds`; not part of the server contract. */
  tickNow: number;
}

const INITIAL_SERVER: Readonly<RecordingStatusResponse> = Object.freeze({
  state: 'idle' as const,
  recording_id: null,
  mode: null,
  started_at: null,
  duration_seconds: 0,
  sample_count: 0,
  file_path: null,
  error: null,
});

const INITIAL_STATE: Readonly<State> = Object.freeze({
  server: INITIAL_SERVER,
  serverLoaded: false,
  serverError: null,
  inFlight: 'none' as InFlight,
  lastError: null,
  tickNow: 0,
});

type Action =
  | { type: 'STATUS_SYNC'; payload: RecordingStatusResponse }
  | { type: 'STATUS_SYNC_FAIL'; payload: string }
  | { type: 'TICK'; payload: number }
  | { type: 'START_BEGIN' }
  | { type: 'START_OK'; payload: StartRecordingResponse }
  | { type: 'START_FAIL'; payload: string }
  | { type: 'STOP_BEGIN' }
  | { type: 'STOP_OK'; payload: StopRecordingResponse }
  | { type: 'STOP_FAIL'; payload: string }
  | { type: 'CLEAR_ERROR' };

function statusEquals(a: RecordingStatusResponse, b: RecordingStatusResponse): boolean {
  return (
    a.state === b.state &&
    a.recording_id === b.recording_id &&
    a.mode === b.mode &&
    a.started_at === b.started_at &&
    a.duration_seconds === b.duration_seconds &&
    a.sample_count === b.sample_count &&
    a.file_path === b.file_path &&
    a.error === b.error
  );
}

function reducer(state: State, action: Action): State {
  switch (action.type) {
    case 'STATUS_SYNC': {
      // Backend is source of truth: when ANY field differs, the whole
      // server slice is replaced. Equality short-circuit returns the
      // SAME state object on full-match polls (idle ticks) so React
      // skips re-renders — this is purely a perf hint, not a merge.
      const next = action.payload;
      if (
        state.serverLoaded &&
        state.serverError === null &&
        statusEquals(state.server, next)
      ) {
        return state;
      }
      return {
        ...state,
        server: next,
        serverLoaded: true,
        serverError: null,
      };
    }

    case 'STATUS_SYNC_FAIL':
      // Do NOT touch `server` — last known good state stays visible.
      if (state.serverError === action.payload) return state;
      return { ...state, serverError: action.payload };

    case 'TICK':
      if (state.tickNow === action.payload) return state;
      return { ...state, tickNow: action.payload };

    case 'START_BEGIN':
      if (state.inFlight === 'starting' && state.lastError === null) return state;
      return { ...state, inFlight: 'starting', lastError: null };

    case 'START_OK': {
      // Optimistic mirror of /recording/start's response onto `server`.
      // The next STATUS_SYNC reconciles any drift (e.g. sample_count
      // climbing from 0). Backend remains the source of truth — this
      // is a flicker-avoidance shim, not state ownership.
      const r = action.payload;
      return {
        ...state,
        server: {
          ...state.server,
          state: 'recording',
          recording_id: r.recording_id,
          mode: r.mode,
          started_at: r.started_at,
          file_path: r.file_path,
          error: null,
        },
        inFlight: 'none',
      };
    }

    case 'START_FAIL':
      return { ...state, inFlight: 'none', lastError: action.payload };

    case 'STOP_BEGIN':
      if (state.inFlight === 'stopping' && state.lastError === null) return state;
      return { ...state, inFlight: 'stopping', lastError: null };

    case 'STOP_OK': {
      // Optimistic transition to idle. The stop response carries the
      // FINAL duration_seconds; we keep it visible until the next
      // STATUS_SYNC arrives with backend-idle (duration_seconds=0).
      // By that point Recorder.tsx will already have navigated away.
      const r = action.payload;
      return {
        ...state,
        server: {
          state: 'idle',
          recording_id: null,
          mode: null,
          started_at: null,
          duration_seconds: r.duration_seconds,
          sample_count: 0,
          file_path: null,
          error: null,
        },
        inFlight: 'none',
      };
    }

    case 'STOP_FAIL':
      return { ...state, inFlight: 'none', lastError: action.payload };

    case 'CLEAR_ERROR':
      if (state.lastError === null && state.serverError === null) return state;
      return { ...state, lastError: null, serverError: null };
  }
}

function formatBackendError(e: unknown): string {
  if (e instanceof BackendError) return e.message;
  if (e instanceof Error) return e.message;
  return String(e);
}

export interface RecordingStoreValue {
  state: RecordingState;
  mode: ApiRecordingMode | null;
  startedAt: string | null;
  sampleCount: number;
  filePath: string | null;
  serverLoaded: boolean;
  serverError: string | null;
  inFlight: InFlight;
  lastError: string | null;
  durationSeconds: number;

  start(mode: ApiRecordingMode): Promise<void>;
  /** Returns the StopRecordingResponse on success (so the caller can read
   *  `job_id` and coordinate downstream navigation), or null on failure
   *  (error is also captured in `lastError`). */
  stop(): Promise<StopRecordingResponse | null>;
  syncStatus(): Promise<void>;
  clearError(): void;
}

const RecordingContext = createContext<RecordingStoreValue | null>(null);

export function RecordingStoreProvider({ children }: { children: ReactNode }) {
  const [state, dispatch] = useReducer(reducer, INITIAL_STATE as State);

  // Latest state for callbacks that read at dispatch time, not at
  // closure-creation time (e.g. the inFlight guards in start/stop).
  const stateRef = useRef<State>(state);
  useEffect(() => {
    stateRef.current = state;
  });

  // Guards dispatch-after-unmount when an inflight request resolves
  // after the Provider tears down.
  const isMountedRef = useRef(true);
  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  // Seq protection: out-of-order /recording/status responses (e.g.
  // backend stalls >1s, two polls in flight) must not stomp a fresher
  // response. Same pattern as queueStore.tsx:243-257.
  const issuedSeqRef = useRef(0);
  const appliedSeqRef = useRef(0);

  const syncStatus = useCallback(async (): Promise<void> => {
    const mySeq = ++issuedSeqRef.current;
    try {
      const status = await recordingServer.getStatus();
      if (!isMountedRef.current) return;
      if (mySeq <= appliedSeqRef.current) return;
      appliedSeqRef.current = mySeq;
      dispatch({ type: 'STATUS_SYNC', payload: status });
    } catch (e: unknown) {
      if (!isMountedRef.current) return;
      if (mySeq <= appliedSeqRef.current) return;
      appliedSeqRef.current = mySeq;
      dispatch({ type: 'STATUS_SYNC_FAIL', payload: formatBackendError(e) });
    }
  }, []);

  const start = useCallback(async (mode: ApiRecordingMode): Promise<void> => {
    // Client-side guard against double-clicks. Backend will also return
    // 409 recorder_not_idle (recording.py:236-247) for the real race;
    // this guard just spares us the round-trip in the common case.
    if (stateRef.current.inFlight !== 'none') return;
    dispatch({ type: 'START_BEGIN' });
    try {
      const resp = await recordingServer.start({ mode });
      if (!isMountedRef.current) return;
      dispatch({ type: 'START_OK', payload: resp });
    } catch (e: unknown) {
      if (!isMountedRef.current) return;
      dispatch({ type: 'START_FAIL', payload: formatBackendError(e) });
    }
  }, []);

  const stop = useCallback(async (): Promise<StopRecordingResponse | null> => {
    if (stateRef.current.inFlight !== 'none') return null;
    dispatch({ type: 'STOP_BEGIN' });
    try {
      const resp = await recordingServer.stop();
      // Dispatch only if still mounted, but return the response either
      // way — the caller may be a parent that survived the unmount.
      if (isMountedRef.current) {
        dispatch({ type: 'STOP_OK', payload: resp });
      }
      return resp;
    } catch (e: unknown) {
      if (isMountedRef.current) {
        dispatch({ type: 'STOP_FAIL', payload: formatBackendError(e) });
      }
      return null;
    }
  }, []);

  const clearError = useCallback((): void => {
    dispatch({ type: 'CLEAR_ERROR' });
  }, []);

  // `isActive` is a primitive — polling/tick effects restart only on
  // true active↔idle flips, not on every server-slice reshuffle.
  const isActive = useMemo(
    () => ACTIVE_STATES.has(state.server.state),
    [state.server.state],
  );

  // Mount-immediate poll. Stable syncStatus → fires only on lifecycle
  // events (mount, StrictMode remount), never on active↔idle flips.
  useEffect(() => {
    void syncStatus();
  }, [syncStatus]);

  // Polling timer. Recreates on active↔idle flip so the interval
  // matches current activity. No immediate refresh here — the mount
  // effect handles the first poll, and every flip is preceded by a
  // dispatch that already reflects backend truth.
  useEffect(() => {
    const ms = isActive ? POLL_INTERVAL_ACTIVE_MS : POLL_INTERVAL_IDLE_MS;
    const handle = setInterval(() => {
      void syncStatus();
    }, ms);
    return () => clearInterval(handle);
  }, [isActive, syncStatus]);

  // Tick timer. Mounted only while active. Immediate first dispatch so
  // `durationSeconds` doesn't read as 0 for up to 1 s after START_OK.
  useEffect(() => {
    if (!isActive) return;
    dispatch({ type: 'TICK', payload: Date.now() });
    const handle = setInterval(() => {
      dispatch({ type: 'TICK', payload: Date.now() });
    }, TICK_INTERVAL_MS);
    return () => clearInterval(handle);
  }, [isActive]);

  // Live duration: derived from started_at (offset-aware ISO; backend
  // sends "...+00:00", but Date.parse also handles 'Z' and naive ISO
  // by falling back to local time — see MDN). Active only while the
  // recorder is actually writing samples; otherwise the server's
  // duration_seconds (including the final value carried by
  // StopRecordingResponse) is shown verbatim.
  const durationSeconds = useMemo<number>(() => {
    if (state.server.state === 'recording' && state.server.started_at !== null) {
      const parsed = Date.parse(state.server.started_at);
      if (Number.isNaN(parsed)) return state.server.duration_seconds;
      return Math.max(0, Math.floor((state.tickNow - parsed) / 1000));
    }
    return state.server.duration_seconds;
  }, [
    state.server.state,
    state.server.started_at,
    state.server.duration_seconds,
    state.tickNow,
  ]);

  const value = useMemo<RecordingStoreValue>(
    () => ({
      state: state.server.state,
      mode: state.server.mode,
      startedAt: state.server.started_at,
      sampleCount: state.server.sample_count,
      filePath: state.server.file_path,
      serverLoaded: state.serverLoaded,
      serverError: state.serverError,
      inFlight: state.inFlight,
      lastError: state.lastError,
      durationSeconds,
      start,
      stop,
      syncStatus,
      clearError,
    }),
    [state, durationSeconds, start, stop, syncStatus, clearError],
  );

  return (
    <RecordingContext.Provider value={value}>{children}</RecordingContext.Provider>
  );
}

export function useRecordingStore(): RecordingStoreValue {
  const ctx = useContext(RecordingContext);
  if (!ctx) {
    throw new Error('useRecordingStore must be used within RecordingStoreProvider');
  }
  return ctx;
}
