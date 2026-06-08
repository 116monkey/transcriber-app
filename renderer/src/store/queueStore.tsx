import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useReducer,
  useRef,
  type ReactNode,
} from 'react';
import { backend, BackendError } from '../api/backendClient';
import { DELETABLE_STATES } from '../lib/jobStates';
import type {
  ConfirmParams,
  JobState,
  JobSummary,
  TranscriptDocument,
} from '../types/backend';

/**
 * Queue store — single source of truth for the transcription pipeline UI.
 *
 * Public actions: addFiles, confirmPending, cancelPending, deleteJob,
 * selectJob, loadTranscript, renameSpeaker, refreshNow, dismissDropErrors.
 *
 * Lifecycle: the Provider polls GET /jobs once on mount, then on an
 * interval of 1500 ms while any job is active, 5000 ms otherwise.
 * Active states are everything except {created, completed, failed}.
 *
 * Race defense: each poll claims a monotonic seq number; only the
 * highest seq that has returned so far is allowed to write to state,
 * so a slow inflight response cannot overwrite a fresher newer one.
 *
 * Convenience selectors: useAwaitingJobs(), useSelectedJob().
 */

const ACTIVE_STATES: ReadonlySet<JobState> = new Set<JobState>([
  'awaiting_confirmation',
  'queued',
  'preprocessing',
  'transcribing',
  'diarization',
  'post_processing',
  'exporting',
]);

const POLL_INTERVAL_ACTIVE_MS = 1500;
const POLL_INTERVAL_IDLE_MS = 5000;

export interface DropError {
  filePath: string;
  message: string;
}

interface State {
  jobs: JobSummary[];
  selectedJobId: string | null;
  transcripts: Record<string, TranscriptDocument>;
  dropErrors: DropError[];
}

const INITIAL_STATE: Readonly<State> = Object.freeze({
  jobs: [] as JobSummary[],
  selectedJobId: null as string | null,
  transcripts: {} as Record<string, TranscriptDocument>,
  dropErrors: [] as DropError[],
});

type Action =
  | { type: 'jobs/set'; payload: JobSummary[] }
  | { type: 'jobs/clearCompleted' }
  | { type: 'jobs/clearQueue' }
  | { type: 'select'; payload: string | null }
  | { type: 'transcript/set'; payload: { jobId: string; transcript: TranscriptDocument } }
  | {
      type: 'transcript/updateSpeakerNames';
      payload: { jobId: string; speakerDisplayNames: Record<string, string> };
    }
  | { type: 'drop-errors/set'; payload: DropError[] }
  | { type: 'drop-errors/clear' };

/**
 * Equality over the fields that actually mutate on the backend. The
 * server bumps updated_at on any change; state and failure_reason are
 * included as a defensive double-check. Adding new fields to
 * JobSummary requires no change here — they ride updated_at.
 */
function jobsListEqual(a: JobSummary[], b: JobSummary[]): boolean {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    const x = a[i];
    const y = b[i];
    if (
      x.job_id !== y.job_id ||
      x.updated_at !== y.updated_at ||
      x.state !== y.state ||
      x.failure_reason !== y.failure_reason
    ) {
      return false;
    }
  }
  return true;
}

function reducer(state: State, action: Action): State {
  switch (action.type) {
    case 'jobs/set': {
      const newJobs = action.payload;
      if (jobsListEqual(state.jobs, newJobs)) return state;

      const liveIds = new Set(newJobs.map(j => j.job_id));
      const selectedJobId =
        state.selectedJobId && liveIds.has(state.selectedJobId)
          ? state.selectedJobId
          : null;

      let transcripts = state.transcripts;
      const cachedIds = Object.keys(transcripts);
      const hasStale = cachedIds.some(id => !liveIds.has(id));
      if (hasStale) {
        const next: Record<string, TranscriptDocument> = {};
        for (const id of cachedIds) {
          if (liveIds.has(id)) next[id] = transcripts[id];
        }
        transcripts = next;
      }

      return { ...state, jobs: newJobs, selectedJobId, transcripts };
    }

    case 'jobs/clearCompleted': {
      // Optimistic local drop of terminal jobs; the public clearCompleted()
      // wrapper follows up with backend.deleteJob() calls and a refreshNow()
      // so the next 'jobs/set' converges to backend truth.
      const remaining = state.jobs.filter(
        j => j.state !== 'completed' && j.state !== 'failed',
      );
      if (remaining.length === state.jobs.length) return state;

      const liveIds = new Set(remaining.map(j => j.job_id));
      const selectedJobId =
        state.selectedJobId && liveIds.has(state.selectedJobId)
          ? state.selectedJobId
          : null;

      let transcripts = state.transcripts;
      const cachedIds = Object.keys(transcripts);
      const hasStale = cachedIds.some(id => !liveIds.has(id));
      if (hasStale) {
        const next: Record<string, TranscriptDocument> = {};
        for (const id of cachedIds) {
          if (liveIds.has(id)) next[id] = transcripts[id];
        }
        transcripts = next;
      }

      return { ...state, jobs: remaining, selectedJobId, transcripts };
    }

    case 'jobs/clearQueue': {
      // Optimistic local drop of every deletable job
      // (awaiting_confirmation, queued, completed, failed). Active
      // states + created stay. The public clearQueue() wrapper
      // follows up with backend.cancelAwaiting / backend.deleteJob
      // calls and a refreshNow() so the next 'jobs/set' converges to
      // backend truth.
      const remaining = state.jobs.filter(
        j => !DELETABLE_STATES.has(j.state),
      );
      if (remaining.length === state.jobs.length) return state;

      const liveIds = new Set(remaining.map(j => j.job_id));
      const selectedJobId =
        state.selectedJobId && liveIds.has(state.selectedJobId)
          ? state.selectedJobId
          : null;

      let transcripts = state.transcripts;
      const cachedIds = Object.keys(transcripts);
      const hasStale = cachedIds.some(id => !liveIds.has(id));
      if (hasStale) {
        const next: Record<string, TranscriptDocument> = {};
        for (const id of cachedIds) {
          if (liveIds.has(id)) next[id] = transcripts[id];
        }
        transcripts = next;
      }

      return { ...state, jobs: remaining, selectedJobId, transcripts };
    }

    case 'select': {
      if (state.selectedJobId === action.payload) return state;
      return { ...state, selectedJobId: action.payload };
    }

    case 'transcript/set': {
      const { jobId, transcript } = action.payload;
      if (state.transcripts[jobId] === transcript) return state;
      return {
        ...state,
        transcripts: { ...state.transcripts, [jobId]: transcript },
      };
    }

    case 'transcript/updateSpeakerNames': {
      const { jobId, speakerDisplayNames } = action.payload;
      const existing = state.transcripts[jobId];
      if (!existing) return state;
      return {
        ...state,
        transcripts: {
          ...state.transcripts,
          [jobId]: { ...existing, speaker_display_names: speakerDisplayNames },
        },
      };
    }

    case 'drop-errors/set':
      return { ...state, dropErrors: action.payload };

    case 'drop-errors/clear':
      if (state.dropErrors.length === 0) return state;
      return { ...state, dropErrors: [] };
  }
}

export interface QueueStoreValue {
  jobs: JobSummary[];
  selectedJobId: string | null;
  transcripts: Record<string, TranscriptDocument>;
  dropErrors: DropError[];

  addFiles(filePaths: string[]): Promise<void>;
  confirmPending(jobIds: string[], params: ConfirmParams): Promise<void>;
  cancelPending(jobIds: string[]): Promise<void>;
  cancelAwaiting(jobId: string, deleteSource: boolean): Promise<void>;
  deleteJob(jobId: string): Promise<void>;
  clearCompleted(): Promise<void>;
  clearQueue(): Promise<void>;
  selectJob(jobId: string | null): void;
  loadTranscript(jobId: string): Promise<void>;
  renameSpeaker(jobId: string, speakerId: string, displayName: string): Promise<void>;
  refreshNow(): Promise<void>;
  dismissDropErrors(): void;
}

const QueueContext = createContext<QueueStoreValue | null>(null);

function describeError(e: unknown): string {
  if (e instanceof BackendError) return e.message || `Backend ${e.status}`;
  if (e instanceof Error) return e.message;
  return String(e);
}

export function QueueStoreProvider({ children }: { children: ReactNode }) {
  const [state, dispatch] = useReducer(reducer, INITIAL_STATE as State);

  // Stable callbacks read the latest state through this ref instead of
  // listing [state] in their deps. Without this, every state change
  // would create new callback identities and re-render every consumer.
  const stateRef = useRef(state);
  useEffect(() => {
    stateRef.current = state;
  }, [state]);

  // Guards against dispatch-after-unmount when an in-flight request
  // resolves after the Provider tears down.
  const isMountedRef = useRef(true);
  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  // Sequence numbers for the race defense: every poll claims a seq,
  // only the highest seq that has returned so far is allowed to write.
  const issuedSeqRef = useRef(0);
  const appliedSeqRef = useRef(0);

  const refreshNow = useCallback(async (): Promise<void> => {
    const mySeq = ++issuedSeqRef.current;
    try {
      const res = await backend.listJobs();
      if (!isMountedRef.current) return;
      if (mySeq <= appliedSeqRef.current) return;
      appliedSeqRef.current = mySeq;
      dispatch({ type: 'jobs/set', payload: res.jobs });
    } catch (e) {
      console.warn('[queueStore] listJobs failed', e);
    }
  }, []);

  const addFiles = useCallback(
    async (filePaths: string[]): Promise<void> => {
      const errors: DropError[] = [];
      for (const filePath of filePaths) {
        try {
          await backend.createJob(filePath);
        } catch (e) {
          errors.push({ filePath, message: describeError(e) });
        }
      }
      await refreshNow();
      if (!isMountedRef.current) return;
      dispatch({ type: 'drop-errors/set', payload: errors });
    },
    [refreshNow],
  );

  const confirmPending = useCallback(
    async (jobIds: string[], params: ConfirmParams): Promise<void> => {
      if (jobIds.length === 0) return;
      try {
        const res = await backend.confirmJobs(jobIds, params);
        if (res.skipped.length > 0) {
          console.warn('[queueStore] confirm skipped some jobs', res.skipped);
        }
      } finally {
        await refreshNow();
      }
    },
    [refreshNow],
  );

  const cancelPending = useCallback(
    async (jobIds: string[]): Promise<void> => {
      if (jobIds.length === 0) return;
      await Promise.allSettled(jobIds.map(id => backend.cancelAwaiting(id)));
      await refreshNow();
    },
    [refreshNow],
  );

  const cancelAwaiting = useCallback(
    async (jobId: string, deleteSource: boolean): Promise<void> => {
      try {
        await backend.cancelAwaiting(jobId, deleteSource);
      } finally {
        await refreshNow();
      }
    },
    [refreshNow],
  );

  const deleteJob = useCallback(
    async (jobId: string): Promise<void> => {
      try {
        await backend.deleteJob(jobId);
      } finally {
        await refreshNow();
      }
    },
    [refreshNow],
  );

  const clearCompleted = useCallback(async (): Promise<void> => {
    const ids = stateRef.current.jobs
      .filter(j => j.state === 'completed' || j.state === 'failed')
      .map(j => j.job_id);
    if (ids.length === 0) return;
    dispatch({ type: 'jobs/clearCompleted' });
    await Promise.allSettled(ids.map(id => backend.deleteJob(id)));
    if (!isMountedRef.current) return;
    await refreshNow();
  }, [refreshNow]);

  const clearQueue = useCallback(async (): Promise<void> => {
    const targets = stateRef.current.jobs.filter(j =>
      DELETABLE_STATES.has(j.state),
    );
    if (targets.length === 0) return;
    const awaitingIds: string[] = [];
    const restIds: string[] = [];
    for (const j of targets) {
      if (j.state === 'awaiting_confirmation') awaitingIds.push(j.job_id);
      else restIds.push(j.job_id);
    }
    dispatch({ type: 'jobs/clearQueue' });
    await Promise.allSettled([
      ...restIds.map(id => backend.deleteJob(id)),
      // No second arg → delete_source=false. Same form as
      // cancelPending (queueStore.tsx) — recording files on disk
      // are not removed by the "clear queue" bulk action.
      ...awaitingIds.map(id => backend.cancelAwaiting(id)),
    ]);
    if (!isMountedRef.current) return;
    await refreshNow();
  }, [refreshNow]);

  const selectJob = useCallback((jobId: string | null): void => {
    dispatch({ type: 'select', payload: jobId });
  }, []);

  const loadTranscript = useCallback(async (jobId: string): Promise<void> => {
    const detail = await backend.getJob(jobId);
    if (!isMountedRef.current) return;
    if (detail.transcript) {
      dispatch({
        type: 'transcript/set',
        payload: { jobId, transcript: detail.transcript },
      });
    }
  }, []);

  const renameSpeaker = useCallback(
    async (
      jobId: string,
      speakerId: string,
      displayName: string,
    ): Promise<void> => {
      const res = await backend.renameSpeaker(jobId, speakerId, displayName);
      if (!isMountedRef.current) return;
      dispatch({
        type: 'transcript/updateSpeakerNames',
        payload: { jobId, speakerDisplayNames: res.speaker_display_names },
      });
    },
    [],
  );

  const dismissDropErrors = useCallback((): void => {
    dispatch({ type: 'drop-errors/clear' });
  }, []);

  // hasActive is a primitive — the polling effect restarts only on
  // true active↔idle flips, not on every job-list reshuffle.
  const hasActive = useMemo(
    () => state.jobs.some(j => ACTIVE_STATES.has(j.state)),
    [state.jobs],
  );

  // Immediate poll on mount (and re-mount under StrictMode). Stable
  // refreshNow → this effect fires only on lifecycle events, never on
  // active↔idle flips.
  useEffect(() => {
    void refreshNow();
  }, [refreshNow]);

  // Polling timer. Re-creates only when active↔idle flips so the
  // interval matches current job activity. No immediate refresh here —
  // every flip is already preceded by a fresh refresh (either from a
  // user action's await refreshNow, or from the polling tick whose
  // dispatch caused the flip in the first place).
  useEffect(() => {
    const ms = hasActive ? POLL_INTERVAL_ACTIVE_MS : POLL_INTERVAL_IDLE_MS;
    const handle = setInterval(() => {
      void refreshNow();
    }, ms);
    return () => clearInterval(handle);
  }, [hasActive, refreshNow]);

  const value = useMemo<QueueStoreValue>(
    () => ({
      jobs: state.jobs,
      selectedJobId: state.selectedJobId,
      transcripts: state.transcripts,
      dropErrors: state.dropErrors,
      addFiles,
      confirmPending,
      cancelPending,
      cancelAwaiting,
      deleteJob,
      clearCompleted,
      clearQueue,
      selectJob,
      loadTranscript,
      renameSpeaker,
      refreshNow,
      dismissDropErrors,
    }),
    [
      state,
      addFiles,
      confirmPending,
      cancelPending,
      cancelAwaiting,
      deleteJob,
      clearCompleted,
      clearQueue,
      selectJob,
      loadTranscript,
      renameSpeaker,
      refreshNow,
      dismissDropErrors,
    ],
  );

  return <QueueContext.Provider value={value}>{children}</QueueContext.Provider>;
}

export function useQueueStore(): QueueStoreValue {
  const ctx = useContext(QueueContext);
  if (!ctx) {
    throw new Error('useQueueStore must be used within QueueStoreProvider');
  }
  return ctx;
}

export function useAwaitingJobs(): JobSummary[] {
  const { jobs } = useQueueStore();
  return useMemo(
    () => jobs.filter(j => j.state === 'awaiting_confirmation'),
    [jobs],
  );
}

export interface SelectedJobView {
  job: JobSummary | null;
  transcript: TranscriptDocument | null;
}

export function useSelectedJob(): SelectedJobView {
  const { jobs, selectedJobId, transcripts } = useQueueStore();
  return useMemo<SelectedJobView>(() => {
    if (selectedJobId === null) return { job: null, transcript: null };
    const job = jobs.find(j => j.job_id === selectedJobId) ?? null;
    const transcript = transcripts[selectedJobId] ?? null;
    return { job, transcript };
  }, [jobs, selectedJobId, transcripts]);
}
