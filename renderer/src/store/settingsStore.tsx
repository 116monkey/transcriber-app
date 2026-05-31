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

export type { Preset } from '../api/modelsClient';
export type Language = 'auto' | 'ru' | 'en';

/**
 * Settings store — local UI preferences persisted to localStorage.
 *
 * Public actions: setPreset, setLanguage, setExportFolder.
 *
 * Lifecycle: on mount the Provider reads PERSISTENCE_KEY once and
 * dispatches LOAD_SETTINGS (falling back to defaults on missing key or
 * malformed JSON). After load, every state change schedules a debounced
 * write 300 ms later — multiple rapid edits collapse to one write.
 *
 * No backend round-trips. Diarization is per-job, not a global setting,
 * and is intentionally absent here.
 */

const PERSISTENCE_KEY = 'transcriber.settings.v1';
const PERSIST_DEBOUNCE_MS = 300;

interface State {
  preset: Preset;
  language: Language;
  exportFolder: string;
  loaded: boolean;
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
});

type Action =
  | { type: 'LOAD_SETTINGS'; payload: PersistedShape }
  | { type: 'SET_PRESET'; payload: Preset }
  | { type: 'SET_LANGUAGE'; payload: Language }
  | { type: 'SET_EXPORT_FOLDER'; payload: string };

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

  setPreset(preset: Preset): void;
  setLanguage(language: Language): void;
  setExportFolder(path: string): void;
}

const SettingsContext = createContext<SettingsStoreValue | null>(null);

export function SettingsProvider({ children }: { children: ReactNode }) {
  const [state, dispatch] = useReducer(reducer, INITIAL_STATE as State);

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

  const value = useMemo<SettingsStoreValue>(
    () => ({
      preset: state.preset,
      language: state.language,
      exportFolder: state.exportFolder,
      loaded: state.loaded,
      setPreset,
      setLanguage,
      setExportFolder,
    }),
    [state, setPreset, setLanguage, setExportFolder],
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
