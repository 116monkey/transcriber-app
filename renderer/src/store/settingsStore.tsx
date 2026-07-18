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
import type { Preset } from '../api/modelsClient';
import { settingsServer } from '../api/settingsServerClient';
import { BackendError } from '../api/http';
import type { AppSettings } from '../types/backend';

export type { Preset } from '../api/modelsClient';
export type Language = 'auto' | 'ru' | 'en';

/**
 * Settings store — two independent slices behind one provider.
 *
 *  - Local slice (preset, language, exportFolder, loaded): persisted to
 *    localStorage with a 300 ms debounce.
 *  - Server slice (debugTapTrace, serverLoaded, serverError): mirrors
 *    backend GET/PATCH /settings via settingsServerClient. Mutations are
 *    optimistic-with-revert; on failure the previous value is restored
 *    and serverError is populated.
 *
 * Lifecycles are independent: localStorage read and backend fetch run
 * in separate mount effects. Diarization is per-job, not a global
 * setting, and is intentionally absent here.
 */

const PERSISTENCE_KEY = 'transcriber.settings.v1';
const PERSIST_DEBOUNCE_MS = 300;

interface State {
  preset: Preset;
  language: Language;
  exportFolder: string;
  loaded: boolean;
  debugTapTrace: boolean | null;
  jazzAutorecord: boolean | null;
  recordingsDir: string | null;
  serverLoaded: boolean;
  serverError: string | null;
}

interface PersistedShape {
  preset: Preset;
  language: Language;
  exportFolder: string;
}

const INITIAL_STATE: Readonly<State> = Object.freeze({
  preset: 'balanced' as Preset,
  language: 'auto' as Language,
  exportFolder: '',
  loaded: false,
  debugTapTrace: null,
  jazzAutorecord: null,
  recordingsDir: null,
  serverLoaded: false,
  serverError: null,
});

type Action =
  | { type: 'LOAD_SETTINGS'; payload: PersistedShape }
  | { type: 'SET_PRESET'; payload: Preset }
  | { type: 'SET_LANGUAGE'; payload: Language }
  | { type: 'SET_EXPORT_FOLDER'; payload: string }
  | { type: 'LOAD_SERVER_SETTINGS_OK'; payload: AppSettings }
  | { type: 'LOAD_SERVER_SETTINGS_FAIL'; payload: string }
  | { type: 'SET_DEBUG_TAP_TRACE'; payload: boolean }
  | { type: 'SET_JAZZ_AUTORECORD'; payload: boolean }
  | { type: 'SET_RECORDINGS_DIR'; payload: string }
  | { type: 'SET_SERVER_ERROR'; payload: string | null };

function reducer(state: State, action: Action): State {
  switch (action.type) {
    case 'LOAD_SETTINGS': {
      const p = action.payload;
      if (
        state.loaded &&
        state.preset === p.preset &&
        state.language === p.language &&
        state.exportFolder === p.exportFolder
      ) {
        return state;
      }
      return {
        ...state,
        preset: p.preset,
        language: p.language,
        exportFolder: p.exportFolder,
        loaded: true,
      };
    }
    case 'SET_PRESET':
      if (state.preset === action.payload) return state;
      return { ...state, preset: action.payload };
    case 'SET_LANGUAGE':
      if (state.language === action.payload) return state;
      return { ...state, language: action.payload };
    case 'SET_EXPORT_FOLDER':
      if (state.exportFolder === action.payload) return state;
      return { ...state, exportFolder: action.payload };
    case 'LOAD_SERVER_SETTINGS_OK': {
      const nextTap = action.payload.debug_tap_trace;
      // Defensive read for the transitional dev case where the renderer
      // has been rebuilt with the new field but the backend hasn't yet
      // — old backend returns AppSettings without `recordings_dir`,
      // which arrives as `undefined`. Coerce to '' so the reducer
      // contract (`string`) holds. After the matching backend ships
      // this branch never fires.
      const nextDir = action.payload.recordings_dir ?? '';
      // Same transitional-dev coercion as recordings_dir: old backend
      // without the field sends undefined — treat as backend default true.
      const nextJazz = action.payload.jazz_autorecord_enabled ?? true;
      if (
        state.serverLoaded &&
        state.debugTapTrace === nextTap &&
        state.jazzAutorecord === nextJazz &&
        state.recordingsDir === nextDir &&
        state.serverError === null
      ) {
        return state;
      }
      return {
        ...state,
        debugTapTrace: nextTap,
        jazzAutorecord: nextJazz,
        recordingsDir: nextDir,
        serverLoaded: true,
        serverError: null,
      };
    }
    case 'LOAD_SERVER_SETTINGS_FAIL':
      if (!state.serverLoaded && state.serverError === action.payload) {
        return state;
      }
      return { ...state, serverError: action.payload };
    case 'SET_DEBUG_TAP_TRACE':
      if (state.debugTapTrace === action.payload) return state;
      return { ...state, debugTapTrace: action.payload };
    case 'SET_JAZZ_AUTORECORD':
      if (state.jazzAutorecord === action.payload) return state;
      return { ...state, jazzAutorecord: action.payload };
    case 'SET_RECORDINGS_DIR':
      if (state.recordingsDir === action.payload) return state;
      return { ...state, recordingsDir: action.payload };
    case 'SET_SERVER_ERROR':
      if (state.serverError === action.payload) return state;
      return { ...state, serverError: action.payload };
  }
}

function isPreset(value: unknown): value is Preset {
  return value === 'fast' || value === 'balanced' || value === 'max_quality';
}

function isLanguage(value: unknown): value is Language {
  return value === 'auto' || value === 'ru' || value === 'en';
}

function loadPersistedState(): PersistedShape | null {
  let raw: string | null;
  try {
    raw = localStorage.getItem(PERSISTENCE_KEY);
  } catch (e) {
    console.warn('[settingsStore] localStorage read failed, using defaults', e);
    return null;
  }
  if (raw === null) {
    console.warn(
      `[settingsStore] no persisted state at "${PERSISTENCE_KEY}", using defaults`,
    );
    return null;
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch (e) {
    console.warn('[settingsStore] failed to parse persisted state, using defaults', e);
    return null;
  }
  if (!parsed || typeof parsed !== 'object') {
    console.warn('[settingsStore] persisted state has unexpected shape, using defaults');
    return null;
  }
  const p = parsed as Record<string, unknown>;
  if (!isPreset(p.preset) || !isLanguage(p.language) || typeof p.exportFolder !== 'string') {
    console.warn('[settingsStore] persisted state failed validation, using defaults');
    return null;
  }
  return {
    preset: p.preset,
    language: p.language,
    exportFolder: p.exportFolder,
  };
}

function writePersistedState(snapshot: PersistedShape): void {
  try {
    localStorage.setItem(PERSISTENCE_KEY, JSON.stringify(snapshot));
  } catch (e) {
    console.warn('[settingsStore] failed to persist state', e);
  }
}

export interface SettingsStoreValue {
  preset: Preset;
  language: Language;
  exportFolder: string;
  loaded: boolean;

  debugTapTrace: boolean | null;
  jazzAutorecord: boolean | null;
  recordingsDir: string | null;
  serverLoaded: boolean;
  serverError: string | null;

  setPreset(preset: Preset): void;
  setLanguage(language: Language): void;
  setExportFolder(path: string): void;
  setDebugTapTrace(next: boolean): Promise<void>;
  setJazzAutorecord(next: boolean): Promise<void>;
  setRecordingsDir(next: string): Promise<void>;
}

function formatBackendError(e: unknown): string {
  if (e instanceof BackendError) return e.message;
  if (e instanceof Error) return e.message;
  return String(e);
}

const SettingsContext = createContext<SettingsStoreValue | null>(null);

export function SettingsProvider({ children }: { children: ReactNode }) {
  const [state, dispatch] = useReducer(reducer, INITIAL_STATE as State);

  // Latest state snapshot for callbacks that need the value at dispatch
  // time, not at closure-creation time (e.g. revert in setDebugTapTrace).
  const stateRef = useRef<State>(state);
  useEffect(() => {
    stateRef.current = state;
  });

  // Read persisted state once on mount. StrictMode double-invokes this
  // effect; the LOAD_SETTINGS reducer guard returns the same state object
  // on the second pass so no extra render occurs.
  useEffect(() => {
    const persisted = loadPersistedState();
    dispatch({
      type: 'LOAD_SETTINGS',
      payload: persisted ?? {
        preset: INITIAL_STATE.preset,
        language: INITIAL_STATE.language,
        exportFolder: INITIAL_STATE.exportFolder,
      },
    });
  }, []);

  // Fetch server settings on mount, retrying with backoff until the
  // first success. The renderer can come up before the backend is
  // ready (dev: vite serves immediately; packaged: supervisor still
  // spinning python). Without retry the initial failure latches into
  // (serverLoaded=false, serverError≠null) forever, because the only
  // other dispatchers that clear serverError are the mutator callbacks,
  // and those bail out while debugTapTrace/recordingsDir are still null.
  //
  // Backoff: 250 → 500 → 1000 → 2000 → 4000 → 5000 ms (cap). Stops on
  // the first OK. StrictMode double-invokes this effect; the second
  // pass starts its own retry chain — both feed the same reducer, whose
  // guards collapse duplicate dispatches.
  useEffect(() => {
    let cancelled = false;
    let retryTimer: ReturnType<typeof setTimeout> | null = null;
    let attempt = 0;

    const fetchOnce = (): void => {
      settingsServer
        .getSettings()
        .then((s) => {
          if (cancelled) return;
          dispatch({ type: 'LOAD_SERVER_SETTINGS_OK', payload: s });
        })
        .catch((e: unknown) => {
          if (cancelled) return;
          dispatch({
            type: 'LOAD_SERVER_SETTINGS_FAIL',
            payload: formatBackendError(e),
          });
          attempt += 1;
          const delayMs = Math.min(5000, 250 * 2 ** Math.min(attempt - 1, 4));
          retryTimer = setTimeout(fetchOnce, delayMs);
        });
    };

    fetchOnce();

    return () => {
      cancelled = true;
      if (retryTimer !== null) clearTimeout(retryTimer);
    };
  }, []);

  // Debounced persistence. The cleanup clears the pending timeout
  // whenever a new change arrives, collapsing bursts into one write.
  // On unmount any pending write is dropped — 300 ms of unsaved state
  // is acceptable for UI preferences.
  const writeTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (!state.loaded) return;

    if (writeTimeoutRef.current !== null) {
      clearTimeout(writeTimeoutRef.current);
    }
    writeTimeoutRef.current = setTimeout(() => {
      writeTimeoutRef.current = null;
      writePersistedState({
        preset: state.preset,
        language: state.language,
        exportFolder: state.exportFolder,
      });
    }, PERSIST_DEBOUNCE_MS);

    return () => {
      if (writeTimeoutRef.current !== null) {
        clearTimeout(writeTimeoutRef.current);
        writeTimeoutRef.current = null;
      }
    };
  }, [state.loaded, state.preset, state.language, state.exportFolder]);

  const setPreset = useCallback((preset: Preset): void => {
    dispatch({ type: 'SET_PRESET', payload: preset });
  }, []);

  const setLanguage = useCallback((language: Language): void => {
    dispatch({ type: 'SET_LANGUAGE', payload: language });
  }, []);

  const setExportFolder = useCallback((path: string): void => {
    dispatch({ type: 'SET_EXPORT_FOLDER', payload: path });
  }, []);

  // Optimistic update + revert on failure. Concurrent clicks are NOT
  // serialized — last response wins; acceptable for a debug-only flag.
  // UI may disable the control while a PATCH is in flight (#5).
  const setDebugTapTrace = useCallback(async (next: boolean): Promise<void> => {
    const prev = stateRef.current.debugTapTrace;
    if (prev === null) {
      console.warn(
        '[settingsStore] setDebugTapTrace called before server settings loaded; ignoring',
      );
      return;
    }
    dispatch({ type: 'SET_DEBUG_TAP_TRACE', payload: next });
    try {
      const resp = await settingsServer.patchSettings({ debug_tap_trace: next });
      dispatch({ type: 'SET_DEBUG_TAP_TRACE', payload: resp.debug_tap_trace });
      dispatch({ type: 'SET_SERVER_ERROR', payload: null });
    } catch (e: unknown) {
      dispatch({ type: 'SET_DEBUG_TAP_TRACE', payload: prev });
      dispatch({ type: 'SET_SERVER_ERROR', payload: formatBackendError(e) });
    }
  }, []);

  // Mirrors setDebugTapTrace: optimistic update + revert on failure.
  const setJazzAutorecord = useCallback(async (next: boolean): Promise<void> => {
    const prev = stateRef.current.jazzAutorecord;
    if (prev === null) {
      console.warn(
        '[settingsStore] setJazzAutorecord called before server settings loaded; ignoring',
      );
      return;
    }
    dispatch({ type: 'SET_JAZZ_AUTORECORD', payload: next });
    try {
      const resp = await settingsServer.patchSettings({
        jazz_autorecord_enabled: next,
      });
      dispatch({
        type: 'SET_JAZZ_AUTORECORD',
        payload: resp.jazz_autorecord_enabled ?? true,
      });
      dispatch({ type: 'SET_SERVER_ERROR', payload: null });
    } catch (e: unknown) {
      dispatch({ type: 'SET_JAZZ_AUTORECORD', payload: prev });
      dispatch({ type: 'SET_SERVER_ERROR', payload: formatBackendError(e) });
    }
  }, []);

  // Mirrors setDebugTapTrace: optimistic update + revert on failure.
  // Empty string is a valid value — backend treats it as "reset to
  // default". The backend's pydantic validator rejects relative paths;
  // we don't pre-validate on the client because the directory picker
  // only returns absolute paths and the "Очистить" button passes ""
  // explicitly. A 422 from the validator surfaces via serverError.
  const setRecordingsDir = useCallback(async (next: string): Promise<void> => {
    const prev = stateRef.current.recordingsDir;
    if (prev === null) {
      console.warn(
        '[settingsStore] setRecordingsDir called before server settings loaded; ignoring',
      );
      return;
    }
    dispatch({ type: 'SET_RECORDINGS_DIR', payload: next });
    try {
      const resp = await settingsServer.patchSettings({ recordings_dir: next });
      dispatch({ type: 'SET_RECORDINGS_DIR', payload: resp.recordings_dir ?? '' });
      dispatch({ type: 'SET_SERVER_ERROR', payload: null });
    } catch (e: unknown) {
      dispatch({ type: 'SET_RECORDINGS_DIR', payload: prev });
      dispatch({ type: 'SET_SERVER_ERROR', payload: formatBackendError(e) });
    }
  }, []);

  const value = useMemo<SettingsStoreValue>(
    () => ({
      preset: state.preset,
      language: state.language,
      exportFolder: state.exportFolder,
      loaded: state.loaded,
      debugTapTrace: state.debugTapTrace,
      jazzAutorecord: state.jazzAutorecord,
      recordingsDir: state.recordingsDir,
      serverLoaded: state.serverLoaded,
      serverError: state.serverError,
      setPreset,
      setLanguage,
      setExportFolder,
      setDebugTapTrace,
      setJazzAutorecord,
      setRecordingsDir,
    }),
    [
      state,
      setPreset,
      setLanguage,
      setExportFolder,
      setDebugTapTrace,
      setJazzAutorecord,
      setRecordingsDir,
    ],
  );

  return <SettingsContext.Provider value={value}>{children}</SettingsContext.Provider>;
}

export function useSettingsStore(): SettingsStoreValue {
  const ctx = useContext(SettingsContext);
  if (!ctx) {
    throw new Error('useSettingsStore must be used within SettingsProvider');
  }
  return ctx;
}

export function useSettingsLoaded(): boolean {
  return useSettingsStore().loaded;
}
