import {
  useCallback,
  useEffect,
  useReducer,
  useRef,
  type JSX,
} from 'react';
import {
  models,
  type InstallStatus,
  type ManualPlacement,
  type ModelsStatus,
  type Preset,
} from '../api/modelsClient';
import { useSettingsStore } from '../store/settingsStore';
import './ModelManagerPanel.css';

/**
 * ModelManagerPanel — Whisper preset installer.
 *
 * Reads its initial state from GET /models/status once on mount. Each
 * "Скачать" click kicks off POST /models/install, then polls
 * GET /models/install/{task_id} every 2 s until the task reaches a
 * terminal state (installed / failed / manual_required). Only one
 * install can run at a time — the active card disables the others'
 * download buttons.
 *
 * Race defense for the install poll: each tick claims a monotonic seq;
 * only the highest seq that has returned so far may write to state,
 * so a slow inflight response cannot overwrite a fresher newer one.
 *
 * Default-preset badge: read from useSettingsStore.preset; we never
 * write back here (preset selection lives in Settings).
 */

const POLL_INSTALL_INTERVAL_MS = 2000;

const PRESET_LABEL: Record<Preset, string> = {
  fast: 'Быстрый (whisper-small)',
  balanced: 'Сбалансированный (whisper-large-v3-turbo)',
  max_quality: 'Максимальное качество (whisper-large-v3)',
};

const PRESET_ORDER: readonly Preset[] = ['fast', 'balanced', 'max_quality'];

interface ActiveTask {
  preset: Preset;
  taskId: string;
  last: InstallStatus | null;
}

interface State {
  status: ModelsStatus | null;
  statusLoading: boolean;
  statusError: string | null;
  activeTask: ActiveTask | null;
  // Stays set after a failed/manual_required task ends, so the card
  // keeps its error/manual UI until the user retries or verifies.
  terminal: Partial<Record<Preset, InstallStatus>>;
}

const INITIAL_STATE: Readonly<State> = Object.freeze({
  status: null,
  statusLoading: true,
  statusError: null,
  activeTask: null,
  terminal: {},
});

type Action =
  | { type: 'STATUS_LOAD_OK'; payload: ModelsStatus }
  | { type: 'STATUS_LOAD_ERR'; payload: string }
  | { type: 'INSTALL_START'; payload: { preset: Preset; taskId: string } }
  | { type: 'INSTALL_TICK'; payload: InstallStatus }
  | { type: 'INSTALL_END' }
  | { type: 'INSTALL_ALREADY_INSTALLED'; payload: Preset }
  | { type: 'TERMINAL_CLEAR'; payload: Preset };

function reducer(state: State, action: Action): State {
  switch (action.type) {
    case 'STATUS_LOAD_OK':
      return {
        ...state,
        status: action.payload,
        statusLoading: false,
        statusError: null,
      };
    case 'STATUS_LOAD_ERR':
      return { ...state, statusLoading: false, statusError: action.payload };
    case 'INSTALL_START': {
      const { preset, taskId } = action.payload;
      const nextTerminal = { ...state.terminal };
      delete nextTerminal[preset];
      return {
        ...state,
        activeTask: { preset, taskId, last: null },
        terminal: nextTerminal,
      };
    }
    case 'INSTALL_TICK': {
      if (state.activeTask === null) return state;
      if (state.activeTask.taskId !== action.payload.task_id) return state;
      return {
        ...state,
        activeTask: { ...state.activeTask, last: action.payload },
      };
    }
    case 'INSTALL_END': {
      if (state.activeTask === null) return state;
      const { preset, last } = state.activeTask;
      const next: State = { ...state, activeTask: null };
      if (
        last !== null &&
        (last.state === 'failed' || last.state === 'manual_required')
      ) {
        next.terminal = { ...state.terminal, [preset]: last };
      }
      return next;
    }
    case 'INSTALL_ALREADY_INSTALLED': {
      if (!(action.payload in state.terminal)) return state;
      const nextTerminal = { ...state.terminal };
      delete nextTerminal[action.payload];
      return { ...state, terminal: nextTerminal };
    }
    case 'TERMINAL_CLEAR': {
      if (!(action.payload in state.terminal)) return state;
      const nextTerminal = { ...state.terminal };
      delete nextTerminal[action.payload];
      return { ...state, terminal: nextTerminal };
    }
  }
}

type CardMode =
  | { kind: 'installed' }
  | { kind: 'missing' }
  | { kind: 'downloading'; percent: number | null }
  | { kind: 'failed'; error: string | null }
  | { kind: 'manual_required'; manual: ManualPlacement };

function resolveCardMode(p: Preset, state: State): CardMode {
  // Active task wins over everything else: even before the first tick
  // lands (last === null), the card must show indeterminate progress
  // rather than flashing back to "missing".
  if (state.activeTask?.preset === p) {
    return {
      kind: 'downloading',
      percent: state.activeTask.last?.percent ?? null,
    };
  }
  const term = state.terminal[p];
  if (term?.state === 'failed') {
    return { kind: 'failed', error: term.error };
  }
  if (term?.state === 'manual_required' && term.manual !== null) {
    return { kind: 'manual_required', manual: term.manual };
  }
  if (state.status?.installed.includes(p)) {
    return { kind: 'installed' };
  }
  return { kind: 'missing' };
}

function describeError(e: unknown): string {
  if (e instanceof Error) return e.message;
  return String(e);
}

interface ModelManagerPanelProps {
  embedded?: boolean;
}

export function ModelManagerPanel({
  embedded = false,
}: ModelManagerPanelProps = {}): JSX.Element {
  const [state, dispatch] = useReducer(reducer, INITIAL_STATE as State);
  const { preset: defaultPreset } = useSettingsStore();

  const isMountedRef = useRef(true);
  const issuedSeqRef = useRef(0);
  const appliedSeqRef = useRef(0);
  const pollHandleRef = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
      if (pollHandleRef.current !== null) {
        clearInterval(pollHandleRef.current);
        pollHandleRef.current = null;
      }
    };
  }, []);

  const refreshStatus = useCallback(async (): Promise<void> => {
    try {
      const next = await models.getStatus();
      if (!isMountedRef.current) return;
      dispatch({ type: 'STATUS_LOAD_OK', payload: next });
    } catch (e) {
      console.warn('[ModelManagerPanel] getStatus failed', e);
      if (!isMountedRef.current) return;
      dispatch({ type: 'STATUS_LOAD_ERR', payload: describeError(e) });
    }
  }, []);

  useEffect(() => {
    void refreshStatus();
  }, [refreshStatus]);

  const stopPolling = useCallback((): void => {
    if (pollHandleRef.current !== null) {
      clearInterval(pollHandleRef.current);
      pollHandleRef.current = null;
    }
  }, []);

  const pollOnce = useCallback(
    async (taskId: string): Promise<void> => {
      const mySeq = ++issuedSeqRef.current;
      let next: InstallStatus;
      try {
        next = await models.getInstallStatus(taskId);
      } catch (e) {
        console.warn('[ModelManagerPanel] getInstallStatus failed', e);
        return;
      }
      if (!isMountedRef.current) return;
      if (mySeq <= appliedSeqRef.current) return;
      appliedSeqRef.current = mySeq;

      dispatch({ type: 'INSTALL_TICK', payload: next });
      if (
        next.state === 'installed' ||
        next.state === 'failed' ||
        next.state === 'manual_required'
      ) {
        stopPolling();
        dispatch({ type: 'INSTALL_END' });
        if (next.state === 'installed') {
          void refreshStatus();
        }
      }
    },
    [refreshStatus, stopPolling],
  );

  const startPolling = useCallback(
    (taskId: string): void => {
      stopPolling();
      issuedSeqRef.current = 0;
      appliedSeqRef.current = 0;
      void pollOnce(taskId);
      pollHandleRef.current = setInterval(() => {
        void pollOnce(taskId);
      }, POLL_INSTALL_INTERVAL_MS);
    },
    [pollOnce, stopPolling],
  );

  const onInstall = useCallback(
    async (preset: Preset): Promise<void> => {
      if (state.activeTask !== null) return;
      try {
        const res = await models.install(preset);
        if (!isMountedRef.current) return;
        if (res.state === 'installed') {
          dispatch({ type: 'INSTALL_ALREADY_INSTALLED', payload: preset });
          void refreshStatus();
          return;
        }
        dispatch({
          type: 'INSTALL_START',
          payload: { preset, taskId: res.task_id },
        });
        startPolling(res.task_id);
      } catch (e) {
        console.warn('[ModelManagerPanel] install failed', e);
      }
    },
    [state.activeTask, refreshStatus, startPolling],
  );

  const onVerify = useCallback(
    async (preset: Preset): Promise<void> => {
      try {
        const res = await models.verify(preset);
        if (!isMountedRef.current) return;
        if (res.ok) {
          dispatch({ type: 'TERMINAL_CLEAR', payload: preset });
          void refreshStatus();
        }
      } catch (e) {
        console.warn('[ModelManagerPanel] verify failed', e);
      }
    },
    [refreshStatus],
  );

  const onOpenFolder = useCallback((path: string): void => {
    void window.api.openFolder(path).catch(e => {
      console.warn('[ModelManagerPanel] openFolder failed', e);
    });
  }, []);

  const rootClass = embedded
    ? 'model-manager model-manager--embedded'
    : 'model-manager';

  if (state.statusLoading) {
    return (
      <section className={rootClass} aria-busy="true">
        <div className="model-manager__loading">Загрузка состояния моделей…</div>
      </section>
    );
  }

  if (state.statusError !== null || state.status === null) {
    return (
      <section className={rootClass}>
        <div className="model-manager__error">
          <span>
            Не удалось получить статус моделей
            {state.statusError ? `: ${state.statusError}` : ''}
          </span>
          <button
            type="button"
            className="model-manager__action"
            onClick={() => void refreshStatus()}
          >
            Повторить
          </button>
        </div>
      </section>
    );
  }

  const network = state.status.network;
  const installInProgress = state.activeTask !== null;

  return (
    <section className={rootClass}>
      <div className="model-manager__network" role="status">
        <NetworkChip label="HuggingFace" ok={network.hf} />
        <NetworkChip label="ModelScope" ok={network.modelscope} />
      </div>

      <ul className="model-manager__list">
        {PRESET_ORDER.map(p => {
          const mode = resolveCardMode(p, state);
          const isDefault = p === defaultPreset;
          return (
            <li key={p} className="model-manager__card">
              <PresetCard
                preset={p}
                isDefault={isDefault}
                mode={mode}
                installInProgress={installInProgress}
                onInstall={onInstall}
                onVerify={onVerify}
                onOpenFolder={onOpenFolder}
              />
            </li>
          );
        })}
      </ul>
    </section>
  );
}

interface NetworkChipProps {
  label: string;
  ok: boolean;
}

function NetworkChip({ label, ok }: NetworkChipProps): JSX.Element {
  return (
    <span
      className={`model-manager__chip model-manager__chip--${ok ? 'ok' : 'down'}`}
    >
      <span className="model-manager__chip-dot" aria-hidden="true" />
      <span>{label}</span>
    </span>
  );
}

interface PresetCardProps {
  preset: Preset;
  isDefault: boolean;
  mode: CardMode;
  installInProgress: boolean;
  onInstall(preset: Preset): void;
  onVerify(preset: Preset): void;
  onOpenFolder(path: string): void;
}

function PresetCard({
  preset,
  isDefault,
  mode,
  installInProgress,
  onInstall,
  onVerify,
  onOpenFolder,
}: PresetCardProps): JSX.Element {
  const header = (
    <header className="model-manager__card-header">
      <span className="model-manager__card-title">
        {PRESET_LABEL[preset]}
        {isDefault && (
          <span className="model-manager__default-badge"> · по умолчанию</span>
        )}
      </span>
    </header>
  );

  if (mode.kind === 'manual_required') {
    return (
      <>
        {header}
        <ManualPlacementBlock
          preset={preset}
          manual={mode.manual}
          onOpenFolder={onOpenFolder}
          onVerify={onVerify}
        />
      </>
    );
  }

  return (
    <>
      {header}
      <div className="model-manager__card-body">
        {mode.kind === 'installed' && (
          <div className="model-manager__installed">
            <span className="model-manager__status-dot" aria-hidden="true" />
            <span>Установлено</span>
          </div>
        )}

        {mode.kind === 'missing' && (
          <div className="model-manager__status-row model-manager__status-row--missing">
            <span>Не установлено</span>
            <button
              type="button"
              className="model-manager__action model-manager__action--primary"
              onClick={() => onInstall(preset)}
              disabled={installInProgress}
            >
              Скачать
            </button>
          </div>
        )}

        {mode.kind === 'downloading' && (
          <div className="model-manager__downloading">
            <ProgressBar percent={mode.percent} />
            <div className="model-manager__downloading-row">
              <span className="model-manager__downloading-label">
                Скачивание…
              </span>
              <button
                type="button"
                className="model-manager__action model-manager__action--primary"
                disabled
              >
                Скачать
              </button>
            </div>
          </div>
        )}

        {mode.kind === 'failed' && (
          <div className="model-manager__status-row model-manager__status-row--failed">
            <span className="model-manager__error-text">
              Ошибка{mode.error ? `: ${mode.error}` : ''}
            </span>
            <button
              type="button"
              className="model-manager__action model-manager__action--primary"
              onClick={() => onInstall(preset)}
              disabled={installInProgress}
            >
              Попробовать снова
            </button>
          </div>
        )}
      </div>
    </>
  );
}

interface ProgressBarProps {
  percent: number | null;
}

function ProgressBar({ percent }: ProgressBarProps): JSX.Element {
  if (percent === null) {
    return (
      <div
        className="model-manager__progress model-manager__progress--indeterminate"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
      >
        <div className="model-manager__progress-bar model-manager__progress-bar--indeterminate" />
      </div>
    );
  }
  const clamped = Math.max(0, Math.min(100, percent));
  return (
    <div
      className="model-manager__progress"
      role="progressbar"
      aria-valuenow={clamped}
      aria-valuemin={0}
      aria-valuemax={100}
    >
      <div
        className="model-manager__progress-bar model-manager__progress-bar--determinate"
        style={{ width: `${clamped}%` }}
      />
    </div>
  );
}

interface ManualPlacementBlockProps {
  preset: Preset;
  manual: ManualPlacement;
  onOpenFolder(path: string): void;
  onVerify(preset: Preset): void;
}

function ManualPlacementBlock({
  preset,
  manual,
  onOpenFolder,
  onVerify,
}: ManualPlacementBlockProps): JSX.Element {
  return (
    <div className="model-manager__manual">
      <div className="model-manager__manual-heading">Скачайте файлы вручную</div>
      <div className="model-manager__manual-text">
        Положите эти файлы в папку:
      </div>
      <div className="model-manager__manual-path" title={manual.target_dir}>
        {manual.target_dir}
      </div>
      <ul className="model-manager__manual-files">
        {manual.files.map(f => (
          <li key={f.name} className="model-manager__manual-file">
            <a
              href={f.url}
              target="_blank"
              rel="noopener noreferrer"
              className="model-manager__manual-link"
            >
              <span>{f.name}</span>
              <span className="model-manager__manual-arrow" aria-hidden="true">
                ↗
              </span>
            </a>
          </li>
        ))}
      </ul>
      <div className="model-manager__manual-actions">
        <button
          type="button"
          className="model-manager__action"
          onClick={() => onOpenFolder(manual.target_dir)}
        >
          Открыть папку
        </button>
        <button
          type="button"
          className="model-manager__action"
          onClick={() => onVerify(preset)}
        >
          Проверить кэш
        </button>
      </div>
    </div>
  );
}
