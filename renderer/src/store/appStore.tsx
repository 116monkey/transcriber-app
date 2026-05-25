import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useReducer,
  type ReactNode,
} from 'react';
import type { BackendStatus } from '../types/window-api';

const INITIAL_STATUS: BackendStatus = {
  state: 'starting',
  last_error: null,
  retry_count: 0,
  child_pid: null,
};

type Action = { type: 'set'; payload: BackendStatus };

function reducer(_state: BackendStatus, action: Action): BackendStatus {
  switch (action.type) {
    case 'set':
      return action.payload;
  }
}

interface AppContextValue {
  backend: BackendStatus;
  retry: () => Promise<void>;
}

const AppContext = createContext<AppContextValue | null>(null);

export function AppStoreProvider({ children }: { children: ReactNode }) {
  const [backend, dispatch] = useReducer(reducer, INITIAL_STATUS);

  useEffect(() => {
    let cancelled = false;

    window.api
      .getBackendStatus()
      .then((status) => {
        if (!cancelled) {
          dispatch({ type: 'set', payload: status });
        }
      })
      .catch(() => {
        // initial fetch may race with main; push events from the supervisor
        // will catch us up shortly.
      });

    const unsubscribe = window.api.onBackendStatusChange((status) => {
      dispatch({ type: 'set', payload: status });
    });

    return () => {
      cancelled = true;
      unsubscribe();
    };
  }, []);

  const retry = useCallback(async () => {
    const next = await window.api.retryBackend();
    dispatch({ type: 'set', payload: next });
  }, []);

  const value = useMemo(() => ({ backend, retry }), [backend, retry]);

  return <AppContext.Provider value={value}>{children}</AppContext.Provider>;
}

export function useAppStore(): AppContextValue {
  const ctx = useContext(AppContext);
  if (!ctx) {
    throw new Error('useAppStore must be used within AppStoreProvider');
  }
  return ctx;
}
