import { useEffect, useState } from 'react';
import { backend, BackendError } from '../api/backendClient';
import { useQueueStore, useSelectedJob } from '../store/queueStore';
import { SpeakerLabel } from './SpeakerLabel';
import type {
  DetectedScenario,
  JobState,
  JobSummary,
  Segment,
  TranscriptDocument,
} from '../types/backend';
import './TranscriptView.css';

/**
 * TranscriptView — right column of the main view. Smart component
 * (no props), reads useQueueStore() / useSelectedJob() directly.
 * Mounted by App.tsx in commit #9.
 *
 * Layout: no width / max-width on the root; parent owns the column.
 *
 * Auto-loads the transcript when the selected job reaches `completed`
 * and the transcript hasn't been fetched yet.
 *
 * Rename promises are passed straight to SpeakerLabel, which handles
 * its own try/catch and saving UI (SpeakerLabel.tsx:115-122).
 */

// DRY-долг: дубликат scenarioLabel из ConfirmationCard.tsx, FileQueue.tsx.
// Вынести в renderer/src/lib/ в Phase 6b/6c вместе с другими label-утилками.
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
      return '';
  }
}

// DRY-долг: повторяет ярлыки из FileQueue.tsx STATE_META.
// Вынести в renderer/src/lib/ в Phase 6b/6c.
function stateLabel(state: JobState): string {
  switch (state) {
    case 'created':
      return 'Создаётся';
    case 'awaiting_confirmation':
      return 'Ожидает подтверждения';
    case 'queued':
      return 'В очереди';
    case 'preprocessing':
      return 'Подготовка';
    case 'transcribing':
      return 'Транскрибация';
    case 'diarization':
      return 'Диаризация';
    case 'post_processing':
      return 'Постобработка';
    case 'exporting':
      return 'Экспорт';
    case 'completed':
      return 'Готово';
    case 'failed':
      return 'Ошибка';
  }
}

// DRY-долг: дубликат из ConfirmationCard.tsx.
// Вынести в renderer/src/lib/ в Phase 6b/6c.
function describeError(e: unknown): string {
  if (e instanceof BackendError) return e.message;
  if (e instanceof Error) return e.message;
  return String(e);
}

function pad2(n: number): string {
  return n.toString().padStart(2, '0');
}

// Always HH:MM:SS for in-segment timestamps so columns visually align
// across a transcript that spans the hour boundary.
function formatTimestamp(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  return `${pad2(Math.floor(s / 3600))}:${pad2(Math.floor((s % 3600) / 60))}:${pad2(s % 60)}`;
}

function formatDuration(seconds: number | null): string | null {
  if (seconds === null) return null;
  const s = Math.max(0, Math.floor(seconds));
  const hh = Math.floor(s / 3600);
  const mm = Math.floor((s % 3600) / 60);
  const ss = s % 60;
  return hh > 0 ? `${hh}:${pad2(mm)}:${pad2(ss)}` : `${mm}:${pad2(ss)}`;
}

// original_filename is a basename (Path.name on backend at
// backend/core/queue_manager.py:248) — no directory component to strip.
function stripExtension(filename: string): string {
  const stripped = filename.replace(/\.[^.]+$/, '');
  return stripped || filename;
}

export function TranscriptView() {
  const { job, transcript } = useSelectedJob();
  const { loadTranscript, renameSpeaker } = useQueueStore();

  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);

  // Auto-load on the (job, state, transcript) transition into
  // (completed, null). transcript in deps so React skips the call
  // once the transcript is populated — and re-triggers if the cache
  // is invalidated (e.g. job removed from `liveIds` in queueStore).
  useEffect(() => {
    if (job === null) return;
    if (job.state !== 'completed') return;
    if (transcript !== null) return;
    void loadTranscript(job.job_id);
  }, [job?.job_id, job?.state, transcript, loadTranscript]);

  // Reset export state when switching jobs so a stale error from
  // job A never lingers on job B's header.
  useEffect(() => {
    setExporting(false);
    setExportError(null);
  }, [job?.job_id]);

  const handleExport = async (): Promise<void> => {
    if (!job || !transcript) return;
    const result = await window.api.showSaveDialog({
      defaultPath: `${stripExtension(job.original_filename)}.md`,
      filters: [{ name: 'Markdown', extensions: ['md'] }],
    });
    if (result.canceled || !result.filePath) return;
    setExporting(true);
    setExportError(null);
    try {
      await backend.saveMarkdownToPath(job.job_id, result.filePath);
    } catch (e) {
      setExportError(describeError(e));
    } finally {
      setExporting(false);
    }
  };

  // Thin pass-through. SpeakerLabel catches rejection internally
  // and rolls back to display mode (SpeakerLabel.tsx:115-122).
  const handleRename =
    (speakerId: string) =>
    async (newName: string): Promise<void> => {
      if (!job) return;
      await renameSpeaker(job.job_id, speakerId, newName);
    };

  if (job === null) {
    return (
      <section className="transcript-view" aria-label="Транскрипт">
        <div className="transcript-view__empty">
          Выберите задачу из очереди
        </div>
      </section>
    );
  }

  if (job.state === 'failed') {
    const reason =
      job.error_message ??
      (job.failure_reason
        ? `сбой: ${job.failure_reason}`
        : 'причина неизвестна');
    return (
      <section className="transcript-view" aria-label="Транскрипт">
        <header className="transcript-view__header">
          <h2
            className="transcript-view__filename"
            title={job.original_filename}
          >
            {job.original_filename}
          </h2>
          <div className="transcript-view__state transcript-view__state--danger">
            Транскрибация не удалась
          </div>
        </header>
        <div className="transcript-view__failure">{reason}</div>
      </section>
    );
  }

  if (job.state !== 'completed') {
    return (
      <section className="transcript-view" aria-label="Транскрипт">
        <header className="transcript-view__header">
          <h2
            className="transcript-view__filename"
            title={job.original_filename}
          >
            {job.original_filename}
          </h2>
          <div className="transcript-view__state">{stateLabel(job.state)}</div>
        </header>
        <div className="transcript-view__pending-hint">
          Транскрипт появится по завершении.
        </div>
      </section>
    );
  }

  if (transcript === null) {
    return (
      <section className="transcript-view" aria-label="Транскрипт">
        <header className="transcript-view__header">
          <h2
            className="transcript-view__filename"
            title={job.original_filename}
          >
            {job.original_filename}
          </h2>
          <div className="transcript-view__state">Загрузка транскрипта…</div>
        </header>
      </section>
    );
  }

  return (
    <CompletedView
      job={job}
      transcript={transcript}
      exporting={exporting}
      exportError={exportError}
      onExport={handleExport}
      onDismissError={() => setExportError(null)}
      onRename={handleRename}
    />
  );
}

interface CompletedViewProps {
  job: JobSummary;
  transcript: TranscriptDocument;
  exporting: boolean;
  exportError: string | null;
  onExport: () => void;
  onDismissError: () => void;
  onRename: (speakerId: string) => (newName: string) => Promise<void>;
}

function CompletedView({
  job,
  transcript,
  exporting,
  exportError,
  onExport,
  onDismissError,
  onRename,
}: CompletedViewProps) {
  const segments = transcript.segments;
  const canExport = segments.length > 0;

  const duration = formatDuration(transcript.source_media.duration_seconds);
  const language = transcript.processing.language;
  const modelName = transcript.processing.model_name;
  const modelPreset = transcript.processing.model_preset;
  // Hide preset for the default "balanced" — keeps the header tight
  // for the common case; surface it only when the user picked fast
  // or max_quality.
  const showPreset = modelPreset !== 'balanced';

  const scenario = scenarioLabel(job.detected_scenario);
  // Transcript metadata is the source of truth; JobSummary fallback
  // is defensive — the current backend always writes diarization
  // metadata when the job reaches `completed`.
  const diarOn =
    transcript.processing.diarization?.enabled ?? job.diarization_enabled;

  const metaParts: string[] = [];
  if (duration !== null) metaParts.push(duration);
  metaParts.push(language);
  metaParts.push(showPreset ? `${modelName} (${modelPreset})` : modelName);

  const tagParts: string[] = [];
  if (scenario) tagParts.push(scenario);
  if (diarOn) tagParts.push('диаризация');

  return (
    <section className="transcript-view" aria-label="Транскрипт">
      <header className="transcript-view__header">
        <div className="transcript-view__header-main">
          <h2
            className="transcript-view__filename"
            title={job.original_filename}
          >
            {job.original_filename}
          </h2>
          <button
            type="button"
            className="transcript-view__export-button"
            onClick={onExport}
            disabled={!canExport || exporting}
            title={
              !canExport
                ? 'Нечего экспортировать'
                : exporting
                  ? 'Сохранение…'
                  : 'Экспорт в Markdown'
            }
          >
            {exporting ? 'Сохранение…' : 'Экспорт .md'}
          </button>
        </div>
        <div className="transcript-view__meta">{metaParts.join(' · ')}</div>
        {tagParts.length > 0 && (
          <div className="transcript-view__tags">{tagParts.join(' · ')}</div>
        )}
      </header>

      {exportError !== null && (
        <div className="transcript-view__error" role="alert">
          <span className="transcript-view__error-msg">
            Не удалось сохранить: {exportError}
          </span>
          <button
            type="button"
            className="transcript-view__error-dismiss"
            onClick={onDismissError}
            aria-label="Закрыть"
            title="Закрыть"
          >
            ×
          </button>
        </div>
      )}

      {segments.length === 0 ? (
        <div className="transcript-view__empty-segments">
          Речь не обнаружена.
        </div>
      ) : (
        <ol className="transcript-view__segments">
          {segments.map(seg => (
            <SegmentItem
              key={seg.id}
              segment={seg}
              displayName={
                seg.speaker !== null
                  ? transcript.speaker_display_names[seg.speaker]
                  : undefined
              }
              onRename={seg.speaker !== null ? onRename(seg.speaker) : null}
            />
          ))}
        </ol>
      )}
    </section>
  );
}

interface SegmentItemProps {
  segment: Segment;
  displayName: string | undefined;
  onRename: ((newName: string) => Promise<void>) | null;
}

function SegmentItem({ segment, displayName, onRename }: SegmentItemProps) {
  return (
    <li className="transcript-view__segment">
      <div className="transcript-view__segment-head">
        <span className="transcript-view__timestamp">
          [{formatTimestamp(segment.start)}]
        </span>
        {segment.speaker !== null && onRename !== null && (
          <SpeakerLabel
            speakerId={segment.speaker}
            displayName={displayName}
            onRename={onRename}
          />
        )}
      </div>
      <p className="transcript-view__text">{segment.text}</p>
    </li>
  );
}
