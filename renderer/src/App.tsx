import { useState, type JSX } from 'react';
import { AppStoreProvider, useAppStore } from './store/appStore';
import { QueueStoreProvider, useSelectedJob } from './store/queueStore';
import { RecordingStoreProvider } from './store/recordingStore';
import { SettingsProvider } from './store/settingsStore';
import { CapabilityStatusBar } from './components/CapabilityStatusBar';
import { ConfirmationCard } from './components/ConfirmationCard';
import { FileQueue } from './components/FileQueue';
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

type Tab = 'recording' | 'queue' | 'settings';

const TAB_LABEL: Record<Tab, string> = {
  recording: 'Записать',
  queue: 'Транскрибировать',
  settings: 'Настройки',
};

const TAB_ORDER: readonly Tab[] = ['recording', 'queue'];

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

interface SettingsButtonProps {
  active: boolean;
  onClick(): void;
}

function SettingsButton({ active, onClick }: SettingsButtonProps): JSX.Element {
  return (
    <button
      type="button"
      className="app-header__gear"
      aria-label="Настройки"
      title="Настройки"
      aria-current={active ? 'page' : undefined}
      onClick={onClick}
    >
      <svg
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
      >
        <circle cx="12" cy="12" r="3" />
        <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z" />
      </svg>
    </button>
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
  const { job } = useSelectedJob();
  const isAwaiting = job?.state === 'awaiting_confirmation';
  return (
    <div className="workspace">
      <aside className="workspace__left">
        <FileQueue />
      </aside>
      <section className="workspace__right">
        {isAwaiting ? <ConfirmationCard /> : <TranscriptView />}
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
        <div className="app-header__right">
          <StatusBadge />
          {isHealthy && (
            <SettingsButton
              active={tab === 'settings'}
              onClick={() => setTab('settings')}
            />
          )}
        </div>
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
        {isHealthy && tab === 'settings' && (
          <div className="app-tabpanel">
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
