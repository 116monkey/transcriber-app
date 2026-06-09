import {
  useEffect,
  useState,
  type DragEvent,
  type KeyboardEvent,
  type MouseEvent,
} from 'react';
import { ClearQueueDialog } from './ClearQueueDialog';
import { DeleteJobDialog } from './DeleteJobDialog';
import { DiarizationChoiceDialog } from './DiarizationChoiceDialog';
import { useQueueStore, type DropError } from '../store/queueStore';
import { DELETABLE_STATES } from '../lib/jobStates';
import { STATE_META, scenarioLabel } from '../lib/jobLabels';
import type { JobState, JobSummary } from '../types/backend';
import './FileQueue.css';

/**
 * FileQueue — drop-zone + Browse button + job list. Smart component:
 * reads useQueueStore() directly, takes no props. Mounted by App.tsx
 * in commit #9; renders nothing pertaining to confirmation or
 * transcript display (those are ConfirmationCard / TranscriptView).
 *
 * Layout: no width / max-width on the root — parent layout in App.tsx
 * decides the column width.
 */

// Filter shown in the system Open dialog. Backend (ffmpeg) accepts
// more than this; the list is purely UX hint for the picker.
const ACCEPT_EXTENSIONS = [
  'mp3',
  'm4a',
  'wav',
  'mp4',
  'mov',
  'mkv',
  'webm',
  'aac',
  'caf',
  'flac',
  'ogg',
  'opus',
];

export function FileQueue() {
  const {
    jobs,
    selectedJobId,
    dropErrors,
    addFiles,
    confirmPending,
    selectJob,
    deleteJob,
    cancelAwaiting,
    clearCompleted,
    clearQueue,
    dismissDropErrors,
  } = useQueueStore();

  // dragenter/dragleave fire for every descendant; a depth counter
  // is the only reliable way to know when the cursor truly left the
  // drop zone.
  const [dragDepth, setDragDepth] = useState(0);

  // UI-side validation errors (files with no on-disk path: blobs,
  // browser-sourced drags). Backend-side errors live in store.dropErrors;
  // FileQueue merges both for display. Cleared together via dismiss.
  const [localDropErrors, setLocalDropErrors] = useState<DropError[]>([]);

  // Open DeleteJobDialog. null = closed. Awaiting jobs route through
  // the dialog (with optional recording-file deletion) instead of the
  // window.confirm path used for terminal jobs.
  const [deleteDialogJob, setDeleteDialogJob] = useState<JobSummary | null>(null);
  const [clearDialogOpen, setClearDialogOpen] = useState(false);
  const [diarizationDialogOpen, setDiarizationDialogOpen] = useState(false);

  // Without this, dropping a file *outside* the drop zone makes
  // Electron navigate the window to file://… . preventDefault on
  // both dragover and drop at the document level neutralizes the
  // browser default for the whole window; the local handlers on the
  // drop zone still run because they preventDefault before bubbling
  // reaches document.
  useEffect(() => {
    const swallow = (e: Event): void => e.preventDefault();
    document.addEventListener('dragover', swallow);
    document.addEventListener('drop', swallow);
    return () => {
      document.removeEventListener('dragover', swallow);
      document.removeEventListener('drop', swallow);
    };
  }, []);

  const handleDragEnter = (e: DragEvent<HTMLDivElement>): void => {
    e.preventDefault();
    setDragDepth(d => d + 1);
  };

  const handleDragOver = (e: DragEvent<HTMLDivElement>): void => {
    e.preventDefault();
  };

  const handleDragLeave = (e: DragEvent<HTMLDivElement>): void => {
    e.preventDefault();
    setDragDepth(d => Math.max(0, d - 1));
  };

  const handleDrop = (e: DragEvent<HTMLDivElement>): void => {
    e.preventDefault();
    // Always reset to 0 — a fast drag in/out series can leave the
    // counter at a stale positive value otherwise.
    setDragDepth(0);

    const files = Array.from(e.dataTransfer.files);
    const validPaths: string[] = [];
    const emptyPathErrors: DropError[] = [];

    for (const file of files) {
      const path = window.api.getDroppedFilePath(file);
      if (path === '') {
        emptyPathErrors.push({
          filePath: file.name || '(без имени)',
          message: 'у файла нет пути на диске',
        });
      } else {
        validPaths.push(path);
      }
    }

    // Clear stale errors from the previous attempt at the start of
    // every drop. addFiles will repopulate store.dropErrors with
    // backend failures from THIS drop only.
    dismissDropErrors();
    setLocalDropErrors(emptyPathErrors);

    if (validPaths.length > 0) {
      void addFiles(validPaths);
    }
  };

  const handleBrowse = async (): Promise<void> => {
    const result = await window.api.showOpenDialog({
      properties: ['openFile', 'multiSelections'],
      filters: [{ name: 'Аудио и видео', extensions: ACCEPT_EXTENSIONS }],
    });
    if (result.canceled || result.filePaths.length === 0) return;
    dismissDropErrors();
    setLocalDropErrors([]);
    await addFiles(result.filePaths);
  };

  const handleDismissErrors = (): void => {
    dismissDropErrors();
    setLocalDropErrors([]);
  };

  const visibleJobs = jobs.filter(j => j.state !== 'created');
  // Display-only newest-first. The canonical order remains backend's
  // GET /jobs (ascending by created_at, queue_manager.list_jobs) and
  // queueStore mirrors it positionally (jobsListEqual). Reversal here
  // does NOT touch the worker — it pulls from an independent
  // asyncio.Queue populated in submit()/confirm_jobs() order
  // (queue_manager.py), not from list_jobs. Future consumers (debug
  // tooling, tests) that hit the API directly still see chronology in
  // ascending order.
  const displayJobs = [...visibleJobs].reverse();
  const combinedErrors: DropError[] = [...dropErrors, ...localDropErrors];
  const dropActive = dragDepth > 0;
  const hasTerminal = jobs.some(
    j => j.state === 'completed' || j.state === 'failed',
  );
  const clearableCount = jobs.reduce(
    (n, j) => (DELETABLE_STATES.has(j.state) ? n + 1 : n),
    0,
  );
  const awaitingIds = jobs
    .filter(j => j.state === 'awaiting_confirmation')
    .map(j => j.job_id);
  const awaitingCount = awaitingIds.length;

  const handleClearCompleted = (): void => {
    // Mirrors the per-row delete confirm (JobRow.handleDeleteClick) —
    // clearing a completed job purges its transcript on the backend
    // just like a single delete.
    const ok = window.confirm(
      'Удалить все завершённые и неудачные задачи? Транскрипты будут удалены безвозвратно.',
    );
    if (ok) void clearCompleted();
  };

  return (
    <>
    <section className="file-queue" aria-label="Очередь файлов">
      <div
        className={
          dropActive
            ? 'file-queue__dropzone file-queue__dropzone--active'
            : 'file-queue__dropzone'
        }
        onDragEnter={handleDragEnter}
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
      >
        <div className="file-queue__dropzone-primary">
          {dropActive ? 'Отпустите, чтобы добавить' : 'Перетащите файлы сюда'}
        </div>
        <div className="file-queue__dropzone-or">или</div>
        <button
          type="button"
          className="file-queue__browse-button"
          onClick={() => void handleBrowse()}
        >
          Выбрать…
        </button>
        <div className="file-queue__dropzone-hint">
          mp3, m4a, wav, mp4, mov, mkv, …
        </div>
      </div>

      {combinedErrors.length > 0 && (
        <div className="file-queue__errors" role="alert">
          <div className="file-queue__errors-header">
            <span>Не удалось добавить:</span>
            <button
              type="button"
              className="file-queue__errors-dismiss"
              onClick={handleDismissErrors}
              aria-label="Закрыть"
              title="Закрыть"
            >
              ×
            </button>
          </div>
          <ul className="file-queue__errors-list">
            {combinedErrors.map((err, idx) => (
              <li
                key={`${err.filePath}-${idx}`}
                className="file-queue__errors-item"
              >
                <span
                  className="file-queue__errors-path"
                  title={err.filePath}
                >
                  {err.filePath}
                </span>
                {' — '}
                <span className="file-queue__errors-msg">{err.message}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="file-queue__list-header">
        <span>Очередь</span>
        <div className="file-queue__list-header-actions">
          {awaitingCount > 0 && (
            <button
              type="button"
              className="file-queue__primary"
              onClick={() => setDiarizationDialogOpen(true)}
              title="Запустить все ожидающие задачи"
            >
              Транскрибировать всё
            </button>
          )}
          <button
            type="button"
            className="file-queue__clear-completed"
            onClick={() => setClearDialogOpen(true)}
            disabled={clearableCount === 0}
            title="Удалить всё из очереди, кроме идущей сейчас транскрибации"
          >
            Очистить очередь
          </button>
          {hasTerminal && (
            <button
              type="button"
              className="file-queue__clear-completed"
              onClick={handleClearCompleted}
              title="Удалить из очереди все завершённые и неудачные задачи"
            >
              Очистить завершённые
            </button>
          )}
        </div>
      </div>
      {visibleJobs.length === 0 ? (
        <div className="file-queue__empty">Пока пусто</div>
      ) : (
        <ul className="file-queue__list" role="list">
          {displayJobs.map(job => {
            const isAwaiting = job.state === 'awaiting_confirmation';
            return (
              <JobRow
                key={job.job_id}
                job={job}
                selected={selectedJobId === job.job_id}
                onSelect={() => selectJob(job.job_id)}
                onDelete={
                  isAwaiting
                    ? () => setDeleteDialogJob(job)
                    : () => void deleteJob(job.job_id)
                }
                confirmInline={!isAwaiting}
              />
            );
          })}
        </ul>
      )}
    </section>
    {deleteDialogJob !== null && (
      <DeleteJobDialog
        job={deleteDialogJob}
        onConfirm={deleteSource => {
          void cancelAwaiting(deleteDialogJob.job_id, deleteSource);
          setDeleteDialogJob(null);
        }}
        onCancel={() => setDeleteDialogJob(null)}
      />
    )}
    {clearDialogOpen && (
      <ClearQueueDialog
        count={clearableCount}
        onConfirm={() => {
          void clearQueue();
          setClearDialogOpen(false);
        }}
        onCancel={() => setClearDialogOpen(false)}
      />
    )}
    {diarizationDialogOpen && (
      <DiarizationChoiceDialog
        onChoose={enabled => {
          void confirmPending(awaitingIds, {
            diarization_enabled: enabled,
            n_speakers_hint: null,
            user_was_not_alone_in_room: false,
          });
          setDiarizationDialogOpen(false);
        }}
        onCancel={() => setDiarizationDialogOpen(false)}
      />
    )}
    </>
  );
}

interface JobRowProps {
  job: JobSummary;
  selected: boolean;
  onSelect: () => void;
  onDelete: () => void;
  confirmInline?: boolean;
}

function confirmCopyFor(job: JobSummary): string {
  // Only `completed` has a transcript on disk; queued/failed don't.
  if (job.state === 'completed') {
    return `Удалить задачу «${job.original_filename}»? Транскрипт будет удалён безвозвратно.`;
  }
  return `Убрать задачу «${job.original_filename}» из очереди?`;
}

function JobRow({
  job,
  selected,
  onSelect,
  onDelete,
  confirmInline = true,
}: JobRowProps) {
  // `created` is filtered out upstream — narrowing here is safe.
  const meta = STATE_META[job.state as Exclude<JobState, 'created'>];
  const canDelete = DELETABLE_STATES.has(job.state);
  const scenario = scenarioLabel(job.detected_scenario);

  const failureLine =
    job.state === 'failed'
      ? job.error_message ??
        (job.failure_reason
          ? `сбой: ${job.failure_reason}`
          : 'причина неизвестна')
      : null;
  const metaText = failureLine ?? (scenario || null);

  const handleKey = (e: KeyboardEvent<HTMLLIElement>): void => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      onSelect();
    }
  };

  const handleDeleteClick = (e: MouseEvent<HTMLButtonElement>): void => {
    e.stopPropagation();
    if (!confirmInline) {
      onDelete();
      return;
    }
    const ok = window.confirm(confirmCopyFor(job));
    if (ok) onDelete();
  };

  return (
    <li
      className={
        selected
          ? 'file-queue__row file-queue__row--selected'
          : 'file-queue__row'
      }
      role="button"
      tabIndex={0}
      onClick={onSelect}
      onKeyDown={handleKey}
      aria-pressed={selected}
    >
      <div className="file-queue__row-main">
        <span
          className={`file-queue__dot file-queue__dot--${meta.token}`}
          aria-hidden="true"
        />
        <span
          className="file-queue__row-filename"
          title={job.original_filename}
        >
          {job.original_filename}
        </span>
        <span
          className={`file-queue__row-state file-queue__row-state--${meta.token}`}
        >
          {meta.label}
        </span>
        {canDelete ? (
          <button
            type="button"
            className="file-queue__row-delete"
            onClick={handleDeleteClick}
            aria-label={`Удалить ${job.original_filename}`}
            title="Удалить из очереди"
          >
            ×
          </button>
        ) : (
          <span
            className="file-queue__row-delete-placeholder"
            aria-hidden="true"
          />
        )}
      </div>
      {metaText !== null && (
        <div className="file-queue__row-meta">{metaText}</div>
      )}
    </li>
  );
}
