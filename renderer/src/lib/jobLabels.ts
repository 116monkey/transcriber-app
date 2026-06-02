import { BackendError } from '../api/backendClient';
import type { DetectedScenario, JobState } from '../types/backend';

/**
 * Shared label / status formatting for the queue UI. Single source of
 * truth for the three components that used to keep near-duplicate
 * copies (ConfirmationCard, FileQueue, TranscriptView).
 */

export type StateToken =
  | 'pending'
  | 'neutral'
  | 'info'
  | 'warning'
  | 'success'
  | 'danger';

export interface StateMeta {
  label: string;
  token: StateToken;
}

// `created` is intentionally absent: it's a sub-second transient
// between POST /jobs and the backend's transition to
// awaiting_confirmation/queued. FileQueue filters those rows out before
// rendering, so the map is keyed on the remaining states only. For the
// pre-completion header in TranscriptView (where the row filter does
// not apply), use stateLabel(), which handles `created` separately.
export const STATE_META: Record<Exclude<JobState, 'created'>, StateMeta> = {
  awaiting_confirmation: { label: 'Ожидает подтверждения', token: 'pending' },
  queued: { label: 'В очереди', token: 'neutral' },
  preprocessing: { label: 'Подготовка', token: 'info' },
  transcribing: { label: 'Транскрибация', token: 'warning' },
  diarization: { label: 'Диаризация', token: 'warning' },
  post_processing: { label: 'Постобработка', token: 'info' },
  exporting: { label: 'Экспорт', token: 'info' },
  completed: { label: 'Готово', token: 'success' },
  failed: { label: 'Ошибка', token: 'danger' },
};

export function stateLabel(state: JobState): string {
  if (state === 'created') return 'Создаётся';
  return STATE_META[state].label;
}

// nullLabel default '' matches FileQueue / TranscriptView. ConfirmationCard
// passes 'тип не определён' for its meta line.
export function scenarioLabel(
  s: DetectedScenario | null,
  nullLabel: string = '',
): string {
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
      return nullLabel;
  }
}

export function describeError(e: unknown): string {
  if (e instanceof BackendError) return e.message;
  if (e instanceof Error) return e.message;
  return String(e);
}
