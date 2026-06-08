import { useEffect, useRef, type MouseEvent } from 'react';
import './DeleteJobDialog.css';

/**
 * Modal confirm for the "clear queue" bulk action. Reuses the visual
 * shell, layout and a11y of DeleteJobDialog — same CSS classes, no
 * separate stylesheet. Stylesheet is imported here too so the dialog
 * renders correctly even if DeleteJobDialog isn't mounted in the same
 * tree on first paint.
 *
 * Affects every job in DELETABLE_STATES (awaiting_confirmation, queued,
 * completed, failed). The currently-running transcription is untouched.
 * Source recordings on disk are NOT removed — no per-item flag here.
 */

interface ClearQueueDialogProps {
  count: number;
  onConfirm(): void;
  onCancel(): void;
}

const TITLE_ID = 'clear-queue-dialog-title';

export function ClearQueueDialog({
  count,
  onConfirm,
  onCancel,
}: ClearQueueDialogProps) {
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

  return (
    <div className="delete-job-dialog__overlay" onClick={handleOverlayClick}>
      <div
        className="delete-job-dialog__panel"
        role="dialog"
        aria-modal="true"
        aria-labelledby={TITLE_ID}
      >
        <h2 id={TITLE_ID} className="delete-job-dialog__title">
          Очистить очередь?
        </h2>
        <p className="delete-job-dialog__body">
          {`Будет удалено ${count} задач(и), включая ожидающие подтверждения. Идущая сейчас транскрибация останется. Записи на диске не будут удалены.`}
        </p>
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
            onClick={onConfirm}
          >
            Очистить
          </button>
        </div>
      </div>
    </div>
  );
}
