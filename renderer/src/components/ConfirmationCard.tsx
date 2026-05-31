import { useId, useState } from 'react';
import { useAwaitingJobs, useQueueStore } from '../store/queueStore';
import { BackendError } from '../api/backendClient';
import type { DetectedScenario, JobSummary } from '../types/backend';
import './ConfirmationCard.css';

/**
 * Confirmation card for jobs in `awaiting_confirmation` state. Collects
 * per-batch transcription parameters and confirms the whole batch via
 * confirmPending. Smart component: reads useAwaitingJobs() and the store
 * directly; returns null when there are no awaiting jobs. The card stays
 * mounted across batches (its parent never unmounts it), so form state
 * must be reset explicitly in success branches of confirm/cancel —
 * useState values would otherwise leak into the next batch.
 */

// Scenarios that have an L/R channel split, i.e. where the
// "I wasn't alone in the room" hint is semantically meaningful.
// uploaded_stereo is included per architecture-v4 §"Поведение по сценариям".
const ONLINE_LIKE: ReadonlySet<DetectedScenario> = new Set<DetectedScenario>([
  'online',
  'uploaded_stereo',
]);

type NSpeakersChoice = 'auto' | '2' | '3' | '4' | '5' | '6+';
const N_SPEAKERS_OPTIONS: ReadonlyArray<NSpeakersChoice> = [
  'auto',
  '2',
  '3',
  '4',
  '5',
  '6+',
];

function nSpeakersToHint(choice: NSpeakersChoice): number | null {
  switch (choice) {
    case 'auto':
      return null;
    // "6+" is a semantic floor: AgglomerativeClustering with n_clusters=6
    // produces exactly six clusters; user renames via UI if reality has more.
    case '6+':
      return 6;
    default:
      return Number(choice);
  }
}

function scenarioLabel(s: DetectedScenario | null): string {
  switch (s) {
    case 'online':
      return 'онлайн-встреча';
    case 'in_person':
      return 'очная встреча';
    case 'uploaded_mono':
      return 'загружен моно файл';
    case 'uploaded_stereo':
      return 'загружен стерео файл';
    case null:
      return 'тип не определён';
  }
}

function pluralFiles(n: number): string {
  const mod100 = n % 100;
  if (mod100 >= 11 && mod100 <= 14) return 'файлов';
  const mod10 = n % 10;
  if (mod10 === 1) return 'файл';
  if (mod10 >= 2 && mod10 <= 4) return 'файла';
  return 'файлов';
}

function describeError(e: unknown): string {
  if (e instanceof BackendError) return e.message;
  if (e instanceof Error) return e.message;
  return String(e);
}

function describeTypeLine(jobs: JobSummary[]): string {
  if (jobs.length === 1) return scenarioLabel(jobs[0].detected_scenario);
  const first = jobs[0].detected_scenario;
  const allSame = jobs.every(j => j.detected_scenario === first);
  return allSame ? scenarioLabel(first) : 'разные типы файлов';
}

export function ConfirmationCard() {
  const jobs = useAwaitingJobs();
  const { confirmPending, cancelPending } = useQueueStore();

  const [diarizationEnabled, setDiarizationEnabled] = useState(false);
  const [nSpeakers, setNSpeakers] = useState<NSpeakersChoice>('auto');
  const [wasNotAlone, setWasNotAlone] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const titleId = useId();

  // Restore defaults for the next batch. Called only on success;
  // on failure we keep the user's choices so they can retry without
  // re-entering them.
  const resetForm = (): void => {
    setSubmitting(false);
    setDiarizationEnabled(false);
    setNSpeakers('auto');
    setWasNotAlone(false);
    setError(null);
  };

  if (jobs.length === 0) return null;

  const isBulk = jobs.length > 1;
  const isAllOnline = jobs.every(
    j => j.detected_scenario !== null && ONLINE_LIKE.has(j.detected_scenario),
  );
  const showNSpeakers = diarizationEnabled;
  const showWasNotAlone = diarizationEnabled && isAllOnline;

  const handleConfirm = async (): Promise<void> => {
    setSubmitting(true);
    setError(null);
    try {
      await confirmPending(
        jobs.map(j => j.job_id),
        {
          diarization_enabled: diarizationEnabled,
          n_speakers_hint: diarizationEnabled ? nSpeakersToHint(nSpeakers) : null,
          user_was_not_alone_in_room: showWasNotAlone ? wasNotAlone : false,
        },
      );
      resetForm();
    } catch (e) {
      setError(describeError(e));
      setSubmitting(false);
    }
  };

  const handleCancel = async (): Promise<void> => {
    setSubmitting(true);
    setError(null);
    try {
      await cancelPending(jobs.map(j => j.job_id));
      resetForm();
    } catch (e) {
      // cancelPending should never throw per current contract
      // (wraps Promise.allSettled), but guard against future regressions.
      setError(describeError(e));
      setSubmitting(false);
    }
  };

  const subtitleText = isBulk
    ? `${jobs.length} ${pluralFiles(jobs.length)}`
    : jobs[0].original_filename;
  const typeText = describeTypeLine(jobs);

  return (
    <section
      className="confirmation-card"
      role="region"
      aria-labelledby={titleId}
    >
      <header className="confirmation-card__header">
        <h2 id={titleId} className="confirmation-card__title">
          Готово к транскрибации
        </h2>
        <div
          className="confirmation-card__subtitle"
          title={isBulk ? undefined : subtitleText}
        >
          {subtitleText}
        </div>
      </header>

      <div className="confirmation-card__meta">Тип: {typeText}</div>

      <div className="confirmation-card__controls">
        <label className="confirmation-card__checkbox">
          <input
            type="checkbox"
            checked={diarizationEnabled}
            disabled={submitting}
            onChange={e => setDiarizationEnabled(e.target.checked)}
          />
          <span>Разделить по спикерам (диаризация)</span>
        </label>

        {showNSpeakers && (
          <div className="confirmation-card__sub-controls">
            <label className="confirmation-card__select-row">
              <span>Количество спикеров:</span>
              <select
                className="confirmation-card__select"
                value={nSpeakers}
                disabled={submitting}
                onChange={e => setNSpeakers(e.target.value as NSpeakersChoice)}
              >
                {N_SPEAKERS_OPTIONS.map(opt => (
                  <option key={opt} value={opt}>
                    {opt === 'auto' ? 'авто' : opt}
                  </option>
                ))}
              </select>
            </label>

            {showWasNotAlone && (
              <label className="confirmation-card__checkbox">
                <input
                  type="checkbox"
                  checked={wasNotAlone}
                  disabled={submitting}
                  onChange={e => setWasNotAlone(e.target.checked)}
                />
                <span>Я был не один в комнате</span>
              </label>
            )}
          </div>
        )}
      </div>

      {error !== null && (
        <div className="confirmation-card__error" role="alert">
          Ошибка: {error}
        </div>
      )}

      <div className="confirmation-card__actions">
        <button
          type="button"
          className="confirmation-card__button confirmation-card__button--secondary"
          onClick={() => void handleCancel()}
          disabled={submitting}
        >
          Отмена
        </button>
        <button
          type="button"
          className="confirmation-card__button confirmation-card__button--primary"
          onClick={() => void handleConfirm()}
          disabled={submitting}
        >
          {submitting ? 'Сохранение…' : 'Транскрибировать'}
        </button>
      </div>
    </section>
  );
}
