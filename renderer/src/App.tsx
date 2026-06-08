import { useState, type JSX } from 'react';
import { AppStoreProvider, useAppStore } from './store/appStore';
import { QueueStoreProvider } from './store/queueStore';
import { RecordingStoreProvider } from './store/recordingStore';
import { SettingsProvider } from './store/settingsStore';
import { CapabilityStatusBar } from './components/CapabilityStatusBar';
import { ConfirmationCard } from './components/ConfirmationCard';
import { FileQueue } from './components/FileQueue';
import { ModelManagerPanel } from './components/ModelManagerPanel';
import { Recorder } from './components/Recorder';
import { Settings } from './components/Settings';
import { TranscriptView } from './components/TranscriptView';
import type { BackendState } from './types/window-api';
import './App.css';

const STATE_LABEL: Record<BackendState, string> = {
  starting: 'запуск',
  warming: 'прогрев',
  healthy: 'работает',
  failed: 'ошибка',
};

type Tab = 'recording' | 'queue' | 'models' | 'settings';

const TAB_LABEL: Record<Tab, string> = {
  recording: 'Записать',
  queue: 'Транскрибировать',
  models: 'Модели',
  settings: 'Настройки',
};

const TAB_ORDER: readonly Tab[] = ['recording', 'queue', 'models', 'settings'];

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

interface TabsProps {
  active: Tab;
  onChange(tab: Tab): void;
}

function Tabs({ active, onChange }: TabsProps): JSX.Element {
  return (
    <div className="app-tabs" role="tablist" aria-label="Разделы">
      {TAB_ORDER.map(tab => {
        const selected = tab === active;
        return (
          <button
            key={tab}
            type="button"
            role="tab"
            id={`tab-${tab}`}
            aria-selected={selected}
            aria-controls={`tabpanel-${tab}`}
            tabIndex={selected ? 0 : -1}
            className="app-tabs__btn"
            onClick={() => onChange(tab)}
          >
            {TAB_LABEL[tab]}
          </button>
        );
      })}
    </div>
  );
}

function QueueWorkspace(): JSX.Element {
  return (
    <div className="workspace">
      <aside className="workspace__left">
        <FileQueue />
      </aside>
      <section className="workspace__right">
        <ConfirmationCard />
        <TranscriptView />
      </section>
    </div>
  );
}

function AppShell() {
  const { backend } = useAppStore();
  const isHealthy = backend.state === 'healthy';
  const [tab, setTab] = useState<Tab>('recording');

  return (
    <div className="app-shell">
      <header className="app-header">
        <h1>TranscriberApp</h1>
        <StatusBadge />
      </header>

      {isHealthy && (
        <>
          <CapabilityStatusBar />
          <Tabs active={tab} onChange={setTab} />
        </>
      )}

      <main className="app-main">
        {!isHealthy && <BackendGate />}
        {isHealthy && tab === 'recording' && (
          <div
            role="tabpanel"
            id="tabpanel-recording"
            aria-labelledby="tab-recording"
            className="app-tabpanel"
          >
            <Recorder onSwitchTab={setTab} />
          </div>
        )}
        {isHealthy && tab === 'queue' && (
          <div
            role="tabpanel"
            id="tabpanel-queue"
            aria-labelledby="tab-queue"
            className="app-tabpanel app-tabpanel--queue"
          >
            <QueueWorkspace />
          </div>
        )}
        {isHealthy && tab === 'models' && (
          <div
            role="tabpanel"
            id="tabpanel-models"
            aria-labelledby="tab-models"
            className="app-tabpanel"
          >
            <ModelManagerPanel />
          </div>
        )}
        {isHealthy && tab === 'settings' && (
          <div
            role="tabpanel"
            id="tabpanel-settings"
            aria-labelledby="tab-settings"
            className="app-tabpanel"
          >
            <Settings />
          </div>
        )}
      </main>
    </div>
  );
}

export default function App() {
  return (
    <AppStoreProvider>
      <SettingsProvider>
        <QueueStoreProvider>
          <RecordingStoreProvider>
            <AppShell />
          </RecordingStoreProvider>
        </QueueStoreProvider>
      </SettingsProvider>
    </AppStoreProvider>
  );
}
