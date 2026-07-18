import { useState, type JSX } from 'react';
import { useRecordingStore } from '../store/recordingStore';
import { useQueueStore } from '../store/queueStore';
import type { ApiRecordingMode } from '../types/backend';
import './Recorder.css';

/**
 * Recorder — the "Запись" tab. Two visual modes driven by store state:
 *
 *   Step 1 (state === 'idle' | 'failed')   → radio mode + Start button.
 *   Step 2 (state ∈ {setting_up, recording, stopping}) → Stop button,
 *                                             timer, channel checks, hint.
 *
 * Owns NO recording state — everything is read from useRecordingStore().
 * The only cross-store wiring is on successful stop: refreshNow() the
 * queue (so the backend-created job appears in queueStore.jobs
 * immediately, not after the next idle poll) and then
 * onSwitchTab('queue'). The backend auto-confirms recording jobs
 * (diarization ON, auto speaker count), so the job lands as `queued`
 * and shows up in FileQueue right away; ConfirmationCard only renders
 * if auto-confirm was skipped (fallback) or for uploaded files.
 */

interface RecorderProps {
  /** Narrow tab type — Recorder only ever switches to the queue.
   *  The App's Tab union is intentionally NOT imported, so this commit
   *  stays independent of the App.tsx wiring commit. */
  onSwitchTab(tab: 'queue'): void;
}

const MODE_ORDER: readonly ApiRecordingMode[] = [
  'online_meeting',
  'in_person_meeting',
];

const MODE_LABELS: Record<ApiRecordingMode, { title: string; desc: string }> = {
  online_meeting: {
    title: 'Онлайн-встреча',
    desc: 'Захват микрофона + системного звука',
  },
  in_person_meeting: {
    title: 'Очная встреча',
    desc: 'Только встроенный микрофон',
  },
};

const HINT_BY_MODE: Record<ApiRecordingMode, string> = {
  online_meeting:
    'Записываются ваш микрофон и системный звук одновременно. ' +
    'Если вы не в наушниках, эхо из колонок будет автоматически удалено из транскрипта.',
  in_person_meeting:
    'Записывается только встроенный микрофон. Подходит для очной встречи или интервью.',
};

function formatHMS(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  const pad = (n: number): string => n.toString().padStart(2, '0');
  return `${pad(h)}:${pad(m)}:${pad(sec)}`;
}

export function Recorder({ onSwitchTab }: RecorderProps): JSX.Element {
  const {
    state,
    mode: serverMode,
    durationSeconds,
    inFlight,
    lastError,
    serverError,
    serverLoaded,
    start,
    stop,
    clearError,
  } = useRecordingStore();
  const { refreshNow } = useQueueStore();

  const [selectedMode, setSelectedMode] = useState<ApiRecordingMode>('online_meeting');

  const isStep2 =
    state === 'setting_up' || state === 'recording' || state === 'stopping';
  // Backend echoes mode while active; fall back to local pick before START_OK.
  const displayMode: ApiRecordingMode = serverMode ?? selectedMode;

  const handleStart = (): void => {
    void start(selectedMode);
  };

  const handleStop = async (): Promise<void> => {
    const resp = await stop();
    if (resp) {
      // refreshNow before tab switch: the new (already queued) job is
      // in queueStore.jobs before the Queue tab renders, so there's no
      // empty-flash.
      await refreshNow();
      onSwitchTab('queue');
    }
    // resp === null → STOP_FAIL; we stay in Step 2 and lastError shows.
  };

  if (isStep2) {
    const stopDisabled =
      state === 'setting_up' || state === 'stopping' || inFlight !== 'none';
    const stopLabel =
      state === 'setting_up'
        ? 'Запуск…'
        : state === 'stopping' || inFlight === 'stopping'
          ? 'Остановка…'
          : 'Остановить запись';
    // Pulse only during true 'recording' — setup/stop transitions
    // would otherwise pulse while the button is disabled, which looks
    // jittery.
    const stopClass =
      state === 'recording'
        ? 'recorder__stop recorder__stop--pulsing'
        : 'recorder__stop';

    return (
      <div className="recorder recorder--active">
        <button
          type="button"
          className={stopClass}
          onClick={() => void handleStop()}
          disabled={stopDisabled}
          aria-label="Остановить запись"
        >
          <span className="recorder__stop-label">{stopLabel}</span>
        </button>

        <div className="recorder__timer" aria-label="Длительность записи">
          {formatHMS(durationSeconds)}
        </div>

        <ul className="recorder__channels" aria-label="Активные каналы">
          <li className="recorder__channel">
            <span className="recorder__channel-check" aria-hidden="true">✓</span>
            <span className="recorder__channel-name">Mic</span>
          </li>
          {displayMode === 'online_meeting' && (
            <li className="recorder__channel">
              <span className="recorder__channel-check" aria-hidden="true">✓</span>
              <span className="recorder__channel-name">System</span>
            </li>
          )}
        </ul>

        <p className="recorder__hint">{HINT_BY_MODE[displayMode]}</p>

        {lastError !== null && (
          <div className="recorder__error" role="alert">
            <span className="recorder__error-text">{lastError}</span>
            <button
              type="button"
              className="recorder__error-dismiss"
              onClick={clearError}
            >
              Скрыть
            </button>
          </div>
        )}

        {serverError !== null && (
          <div className="recorder__server-error" role="status">
            Связь со статусом записи потеряна: {serverError}
          </div>
        )}
      </div>
    );
  }

  // Step 1.
  const startDisabled = !serverLoaded || inFlight !== 'none';
  const startLabel = inFlight === 'starting' ? 'Запуск…' : 'Начать запись';
  const startTitle = !serverLoaded
    ? 'Подождите подключения к бэкенду'
    : inFlight === 'starting'
      ? 'Запуск записи…'
      : undefined;

  return (
    <div className="recorder recorder--idle">
      <fieldset className="recorder__modes" disabled={inFlight !== 'none'}>
        <legend className="recorder__modes-legend">Что записываем?</legend>
        {MODE_ORDER.map((mode) => {
          const meta = MODE_LABELS[mode];
          const selected = selectedMode === mode;
          return (
            <label
              key={mode}
              className={
                selected
                  ? 'recorder__mode recorder__mode--selected'
                  : 'recorder__mode'
              }
            >
              <input
                type="radio"
                name="recording-mode"
                value={mode}
                checked={selected}
                onChange={() => setSelectedMode(mode)}
                className="recorder__mode-radio"
              />
              <span className="recorder__mode-body">
                <span className="recorder__mode-title">{meta.title}</span>
                <span className="recorder__mode-desc">{meta.desc}</span>
              </span>
            </label>
          );
        })}
      </fieldset>

      <button
        type="button"
        className="recorder__start"
        onClick={handleStart}
        disabled={startDisabled}
        title={startTitle}
      >
        {startLabel}
      </button>

      {lastError !== null && (
        <div className="recorder__error" role="alert">
          <span className="recorder__error-text">{lastError}</span>
          <button
            type="button"
            className="recorder__error-dismiss"
            onClick={clearError}
          >
            Скрыть
          </button>
        </div>
      )}

      {serverError !== null && (
        <div className="recorder__server-error" role="status">
          Связь со статусом записи потеряна: {serverError}
        </div>
      )}
    </div>
  );
}
