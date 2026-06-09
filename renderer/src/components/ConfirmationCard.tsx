import { useEffect, useId, useState } from 'react';
import { useSelectedJob, useQueueStore } from '../store/queueStore';
import { describeError, scenarioLabel } from '../lib/jobLabels';
import type { DetectedScenario } from '../types/backend';
import './ConfirmationCard.css';

/**
 * Confirmation card for one selected awaiting job. Collects per-job
 * transcription parameters and confirms that single job via
 * confirmPending. Smart component: reads useSelectedJob() and the store
 * directly; returns null when the selected job is missing or not in
 * `awaiting_confirmation` state. The card may stay mounted while the
 * user switches between awaiting jobs, so form state is reset both in
 * the success branch of confirm and on selected job id change —
 * useState values would otherwise leak across selections.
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

export function ConfirmationCard() {
  const { job } = useSelectedJob();
  const { confirmPending } = useQueueStore();
  const awaitingJob =
    job !== null && job.state === 'awaiting_confirmation' ? job : null;

  const [diarizationEnabled, setDiarizationEnabled] = useState(false);
  const [nSpeakers, setNSpeakers] = useState<NSpeakersChoice>('auto');
  const [wasNotAlone, setWasNotAlone] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const titleId = useId();

  // Restore defaults for the next selection. Called only on success;
  // on failure we keep the user's choices so they can retry without
  // re-entering them.
  const resetForm = (): void => {
    setSubmitting(false);
    setDiarizationEnabled(false);
    setNSpeakers('auto');
    setWasNotAlone(false);
    setError(null);
  };

  // Reset form when the user switches between awaiting jobs so stale
  // choices from job A never linger on job B's card.
  useEffect(() => {
    setSubmitting(false);
    setDiarizationEnabled(false);
    setNSpeakers('auto');
    setWasNotAlone(false);
    setError(null);
  }, [awaitingJob?.job_id]);

  if (awaitingJob === null) return null;

  const isOnline =
    awaitingJob.detected_scenario !== null &&
    ONLINE_LIKE.has(awaitingJob.detected_scenario);
  const showNSpeakers = diarizationEnabled;
  const showWasNotAlone = diarizationEnabled && isOnline;

  const handleConfirm = async (): Promise<void> => {
    setSubmitting(true);
    setError(null);
    try {
      await confirmPending(
        [awaitingJob.job_id],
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

  const subtitleText = awaitingJob.original_filename;
  const typeText = scenarioLabel(awaitingJob.detected_scenario, 'тип не определён');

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
        <div className="confirmation-card__subtitle" title={subtitleText}>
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
