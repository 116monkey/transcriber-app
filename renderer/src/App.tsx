import { AppStoreProvider, useAppStore } from './store/appStore';
import type { BackendState } from './types/window-api';

const BADGE_COLOR: Record<BackendState, string> = {
  starting: '#888888',
  warming: '#888888',
  healthy: '#3aa676',
  failed: '#cc4b4b',
};

function StatusBadge() {
  const { backend, retry } = useAppStore();
  const color = BADGE_COLOR[backend.state];

  const onRetry = (): void => {
    void retry();
  };

  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
      <span
        style={{
          display: 'inline-flex',
          alignItems: 'center',
          gap: 6,
          padding: '4px 10px',
          borderRadius: 999,
          fontSize: 12,
          color: '#fff',
          backgroundColor: color,
        }}
      >
        <span
          style={{
            width: 6,
            height: 6,
            borderRadius: '50%',
            backgroundColor: '#fff',
            opacity: 0.85,
          }}
        />
        backend: {backend.state}
      </span>
      {backend.state === 'failed' && (
        <>
          {backend.last_error && (
            <span style={{ fontSize: 11, color: '#999' }}>{backend.last_error}</span>
          )}
          <button
            type="button"
            onClick={onRetry}
            style={{
              padding: '4px 12px',
              fontSize: 12,
              borderRadius: 4,
              border: '1px solid #888',
              background: '#2a2a2a',
              color: '#fff',
              cursor: 'pointer',
            }}
          >
            Retry
          </button>
        </>
      )}
    </div>
  );
}

function AppShell() {
  return (
    <div
      style={{
        minHeight: '100vh',
        background: '#1e1e1e',
        color: '#eaeaea',
        fontFamily:
          '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif',
        padding: '24px 32px',
        display: 'flex',
        flexDirection: 'column',
        gap: 32,
        boxSizing: 'border-box',
      }}
    >
      <header
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
        }}
      >
        <h1 style={{ fontSize: 18, margin: 0, fontWeight: 600 }}>TranscriberApp</h1>
        <StatusBadge />
      </header>
      <main
        style={{
          flex: 1,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          color: '#666',
          fontSize: 14,
        }}
      >
        UI коминг в Phase 6
      </main>
    </div>
  );
}

export default function App() {
  return (
    <AppStoreProvider>
      <AppShell />
    </AppStoreProvider>
  );
}
