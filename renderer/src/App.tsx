import { AppStoreProvider, useAppStore } from './store/appStore';
import { QueueStoreProvider } from './store/queueStore';
import { ConfirmationCard } from './components/ConfirmationCard';
import { FileQueue } from './components/FileQueue';
import { TranscriptView } from './components/TranscriptView';
import type { BackendState } from './types/window-api';
import './App.css';

const STATE_LABEL: Record<BackendState, string> = {
  starting: 'запуск',
  warming: 'прогрев',
  healthy: 'работает',
  failed: 'ошибка',
};

function StatusBadge() {
  const { backend, retry } = useAppStore();

  const onRetry = (): void => {
    void retry();
  };

  return (
    <div className="app-status">
      <span className={`app-status__badge app-status__badge--${backend.state}`}>
        <span className="app-status__dot" aria-hidden="true" />
        {STATE_LABEL[backend.state]}
      </span>
      {backend.state === 'failed' && (
        <>
          {backend.last_error !== null && (
            <span className="app-status__error" title={backend.last_error}>
              {backend.last_error}
            </span>
          )}
          <button type="button" className="app-status__retry" onClick={onRetry}>
            Retry
          </button>
        </>
      )}
    </div>
  );
}

function BackendGate() {
  const { backend } = useAppStore();

  const message =
    backend.state === 'starting'
      ? 'Запуск бэкенда…'
      : backend.state === 'warming'
        ? 'Прогрев бэкенда…'
        : 'Бэкенд недоступен.';

  const detail =
    backend.state === 'failed' && backend.last_error !== null
      ? backend.last_error
      : null;

  return (
    <div className="app-gate" role="status">
      <div className="app-gate__message">{message}</div>
      {detail !== null && <div className="app-gate__detail">{detail}</div>}
    </div>
  );
}

function AppShell() {
  const { backend } = useAppStore();
  const isHealthy = backend.state === 'healthy';

  return (
    <div className="app-shell">
      <header className="app-header">
        <h1>TranscriberApp</h1>
        <StatusBadge />
      </header>
      <main className="app-main">
        {isHealthy ? (
          <div className="workspace">
            <aside className="workspace__left">
              <FileQueue />
            </aside>
            <section className="workspace__right">
              <ConfirmationCard />
              <TranscriptView />
            </section>
          </div>
        ) : (
          <BackendGate />
        )}
      </main>
    </div>
  );
}

export default function App() {
  return (
    <AppStoreProvider>
      <QueueStoreProvider>
        <AppShell />
      </QueueStoreProvider>
    </AppStoreProvider>
  );
}
