import type { JobState } from '../types/backend';

/**
 * States that can be removed from the queue without aborting an
 * in-flight ASR pipeline. Active states (preprocessing, transcribing,
 * diarization, post_processing, exporting) are not here — the backend
 * answers DELETE /jobs/{id} with 409 for them. `created` is also out:
 * it's a transient state that never reaches the UI.
 *
 * Routing on the renderer side:
 *   awaiting_confirmation → DELETE /jobs/{id}/cancel (cancelAwaiting)
 *   queued | completed | failed → DELETE /jobs/{id} (deleteJob)
 */
export const DELETABLE_STATES: ReadonlySet<JobState> = new Set<JobState>([
  'awaiting_confirmation',
  'queued',
  'completed',
  'failed',
]);
