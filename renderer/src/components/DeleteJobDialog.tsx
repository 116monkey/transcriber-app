import {
  useEffect,
  useRef,
  useState,
  type MouseEvent,
} from 'react';
import type { JobState, JobSummary } from '../types/backend';
import './DeleteJobDialog.css';

/**
 * Modal confirm for removing a job from the queue.
 *
 * Used (in B2) only for awaiting_confirmation jobs — those ingested
 * but not yet confirmed. For recording-mode jobs the user can
 * additionally request deletion of the underlying recording WAV; the
 * checkbox is suppressed for uploaded files since those live outside
 * recordings/ and the backend would refuse to touch them.
 *
 * Esc and overlay click both cancel. Focus opens on the Cancel button
 * to keep the destructive action one deliberate keystroke away.
 */

interface DeleteJobDialogProps {
  job: JobSummary;
  onConfirm(deleteSource: boolean): void;
  onCancel(): void;
}

const TITLE_ID = 'delete-job-dialog-title';

function bodyCopy(state: JobState): string {
  if (state === 'awaiting_confirmation') {
    return 'Задача ещё не запущена. Удаление уберёт её из очереди.';
  }
  return 'Транскрипт будет удалён безвозвратно.';
}

export function DeleteJobDialog({
  job,
  onConfirm,
  onCancel,
}: DeleteJobDialogProps) {
  const [deleteSource, setDeleteSource] = useState(false);
  const cancelRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    cancelRef.current?.focus();
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') onCancel();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onCancel]);

  const handleOverlayClick = (e: MouseEvent<HTMLDivElement>): void => {
    if (e.target === e.currentTarget) onCancel();
  };

  const showRecordingOption = job.recording_mode !== null;

  return (
    <div
      className="delete-job-dialog__overlay"
      onClick={handleOverlayClick}
    >
      <div
        className="delete-job-dialog__panel"
        role="dialog"
        aria-modal="true"
        aria-labelledby={TITLE_ID}
      >
        <h2 id={TITLE_ID} className="delete-job-dialog__title">
          Удалить из очереди?
        </h2>
        <p
          className="delete-job-dialog__filename"
          title={job.original_filename}
        >
          {job.original_filename}
        </p>
        <p className="delete-job-dialog__body">{bodyCopy(job.state)}</p>
        {showRecordingOption && (
          <label className="delete-job-dialog__option">
            <input
              type="checkbox"
              checked={deleteSource}
              onChange={e => setDeleteSource(e.target.checked)}
            />
            Также удалить файл записи с диска
          </label>
        )}
        <div className="delete-job-dialog__actions">
          <button
            ref={cancelRef}
            type="button"
            className="delete-job-dialog__cancel"
            onClick={onCancel}
          >
            Отмена
          </button>
          <button
            type="button"
            className="delete-job-dialog__confirm"
            onClick={() => onConfirm(deleteSource)}
          >
            Удалить
          </button>
        </div>
      </div>
    </div>
  );
}
