import {
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type KeyboardEvent,
} from 'react';
import './SpeakerLabel.css';

export interface SpeakerLabelProps {
  speakerId: string | null;
  /** From transcript.speaker_display_names; undefined when no override. */
  displayName?: string;
  /**
   * Called when the user submits a new name. Pass-through of the trimmed
   * input — including the empty string, which the backend treats as
   * "clear override" (see update_speaker_name in
   * backend/asr/speaker_names.py). The component awaits the returned
   * promise and shows a dimmed state until it settles; on rejection it
   * console.errors and drops back to the previous display.
   */
  onRename: (newName: string) => Promise<void>;
  /** Default true. When false the label renders as plain text — no
   *  click target, no hover affordance, no keyboard focus. */
  editable?: boolean;
}

type State =
  | { mode: 'display' }
  | { mode: 'editing'; value: string }
  | { mode: 'saving'; value: string };

const SPEAKER_DEFAULTS: Readonly<Record<string, string>> = {
  you: 'Вы',
  remote: 'Собеседник',
};

/**
 * Mirrors backend get_display_name in backend/asr/speaker_names.py.
 * Contract regex: ^(you|remote|local_\d+|remote_\d+|speaker_\d+)$.
 * Non-matching inputs fall through to the id verbatim (defensive).
 */
export function defaultDisplayName(speakerId: string): string {
  if (speakerId in SPEAKER_DEFAULTS) return SPEAKER_DEFAULTS[speakerId];
  if (speakerId.startsWith('speaker_')) {
    return `Спикер ${speakerId.slice('speaker_'.length)}`;
  }
  if (speakerId.startsWith('local_')) {
    return `Локальный ${speakerId.slice('local_'.length)}`;
  }
  if (speakerId.startsWith('remote_')) {
    return `Спикер ${speakerId.slice('remote_'.length)} (удалённый)`;
  }
  return speakerId;
}

export function SpeakerLabel({
  speakerId,
  displayName,
  onRename,
  editable = true,
}: SpeakerLabelProps) {
  const [state, setState] = useState<State>({ mode: 'display' });
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (state.mode === 'editing' && inputRef.current) {
      inputRef.current.focus();
      inputRef.current.select();
    }
  }, [state.mode]);

  if (speakerId === null) {
    return <span className="speaker-label speaker-label--empty" />;
  }

  const computedName = displayName ?? defaultDisplayName(speakerId);

  if (state.mode === 'saving') {
    // Focus is lost while saving; restore happens implicitly when the
    // span remounts in the same DOM slot. Acceptable on loopback
    // (~150 ms). If this becomes noticeable, restore via
    // inputRef.current?.blur() before transitioning + imperative focus
    // on the rendered span.
    return (
      <span className="speaker-label speaker-label--saving">
        {state.value}
      </span>
    );
  }

  if (state.mode === 'editing') {
    const value = state.value;

    const cancel = (): void => setState({ mode: 'display' });

    /**
     * Submit handler. Trimmed value is forwarded to onRename verbatim,
     * including the empty string (backend interprets that as "clear
     * override").
     *
     * Blur behavior: blur acts as submit, not cancel. This matches
     * macOS Finder rename and Google Sheets — user expectation is
     * "leave the field → save". Tab away mid-edit will persist the
     * partial input. To discard without saving, the user must press
     * Escape before the blur. This is intentional; mistaken renames
     * can be redone by clicking the label again.
     */
    const submit = async (): Promise<void> => {
      const trimmed = value.trim();
      if (trimmed === computedName) {
        cancel();
        return;
      }
      setState({ mode: 'saving', value });
      try {
        await onRename(trimmed);
      } catch (e) {
        console.error('[SpeakerLabel] rename failed', e);
      } finally {
        setState({ mode: 'display' });
      }
    };

    return (
      <input
        ref={inputRef}
        type="text"
        className="speaker-label speaker-label--input"
        value={value}
        aria-label={`Переименовать спикера: ${computedName}`}
        onChange={(e: ChangeEvent<HTMLInputElement>) =>
          setState({ mode: 'editing', value: e.target.value })
        }
        onKeyDown={(e: KeyboardEvent<HTMLInputElement>) => {
          if (e.key === 'Enter') {
            e.preventDefault();
            void submit();
          } else if (e.key === 'Escape') {
            e.preventDefault();
            cancel();
          }
        }}
        onBlur={() => {
          void submit();
        }}
      />
    );
  }

  // Display mode.
  const enterEdit = (): void => {
    setState({ mode: 'editing', value: computedName });
  };

  const handleKey = (e: KeyboardEvent<HTMLSpanElement>): void => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      enterEdit();
    }
  };

  return (
    <span
      className={
        editable
          ? 'speaker-label speaker-label--editable'
          : 'speaker-label'
      }
      role={editable ? 'button' : undefined}
      tabIndex={editable ? 0 : undefined}
      aria-label={editable ? `Переименовать спикера: ${computedName}` : undefined}
      onClick={editable ? enterEdit : undefined}
      onKeyDown={editable ? handleKey : undefined}
    >
      {computedName}
    </span>
  );
}
