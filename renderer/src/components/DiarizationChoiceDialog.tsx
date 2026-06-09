import { useEffect, useRef, useState, type MouseEvent } from 'react';
import './DeleteJobDialog.css';

/**
 * Modal choice for the bulk «Транскрибировать всё» action.
 * Reuses the visual shell, layout and a11y of DeleteJobDialog —
 * same CSS classes, no separate stylesheet (mirrors ClearQueueDialog).
 *
 * Asks one question: diarization on/off. Default is OFF per the
 * non-negotiable rule «By default diarization is OFF». Esc and
 * overlay-click cancel without starting anything; awaiting jobs
 * remain in awaiting_confirmation.
 */

interface DiarizationChoiceDialogProps {
  onChoose(diarizationEnabled: boolean): void;
  onCancel(): void;
}

const TITLE_ID = 'diarization-choice-dialog-title';

export function DiarizationChoiceDialog({
  onChoose,
  onCancel,
}: DiarizationChoiceDialogProps) {
  const [diarizationEnabled, setDiarizationEnabled] = useState(false);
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
          Запустить все ожидающие задачи
        </h2>
        <label className="delete-job-dialog__option">
          <input
            type="checkbox"
            checked={diarizationEnabled}
            onChange={e => setDiarizationEnabled(e.target.checked)}
          />
          Разделить по спикерам (диаризация)
        </label>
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
            className="delete-job-dialog__confirm delete-job-dialog__confirm--primary"
            onClick={() => onChoose(diarizationEnabled)}
          >
            Транскрибировать
          </button>
        </div>
      </div>
    </div>
  );
}
