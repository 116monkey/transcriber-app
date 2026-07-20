import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type JSX,
} from 'react';
import {
  useSettingsStore,
  type Language,
  type Preset,
} from '../store/settingsStore';
import { useCapabilities } from '../hooks/useCapabilities';
import { settingsServer } from '../api/settingsServerClient';
import type { DiagnosticBundleResponse } from '../types/backend';
import { ModelManagerPanel } from './ModelManagerPanel';
import './Settings.css';

/**
 * Settings — preferences panel mounted as the "Настройки" tab.
 *
 * State sources:
 *  - useSettingsStore — preset, language, exportFolder (localStorage)
 *    AND debugTapTrace / serverLoaded / serverError (backend /settings).
 *  - useCapabilities — single-shot GET /settings/capabilities for paths.
 *
 * Diarization is intentionally absent — it is a per-job decision,
 * configured in ConfirmationCard, never a global setting.
 *
 * The Diagnostics section toggles debug_tap_trace through the store
 * (optimistic + revert) and triggers GET /diagnostics/bundle directly
 * via settingsServer. Bundle result lives in component-local state — a
 * one-shot action whose result is only meaningful while the panel is
 * open.
 */

const PRESET_LABEL: Record<Preset, string> = {
  fast: 'Быстрый',
  balanced: 'Сбалансированный',
  max_quality: 'Максимальное качество',
};

const LANGUAGE_LABEL: Record<Language, string> = {
  auto: 'Авто',
  ru: 'Русский',
  en: 'English',
};

const PRESET_OPTIONS: Preset[] = ['fast', 'balanced', 'max_quality'];
const LANGUAGE_OPTIONS: Language[] = ['auto', 'ru', 'en'];

const COPIED_FEEDBACK_MS = 1500;

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function formatErr(e: unknown): string {
  if (e instanceof Error) return e.message;
  return String(e);
}

function parentDir(absPath: string): string {
  // macOS-POSIX. Backend always returns absolute paths; this collapses
  // the trailing /<filename> to reveal the containing folder.
  return absPath.replace(/\/[^/]+$/, '');
}

interface PathRowProps {
  label: string;
  path: string | null;
}

function PathRow({ label, path }: PathRowProps): JSX.Element {
  const ready = path !== null && path !== '';
  const onOpen = useCallback((): void => {
    if (!ready || path === null) return;
    void window.api.openFolder(path).catch(e => {
      console.warn('[Settings] openFolder failed', e);
    });
  }, [path, ready]);

  const display = path === null ? '…' : path === '' ? '—' : path;

  return (
    <div className="settings__path-row">
      <span className="settings__path-label">{label}</span>
      <span className="settings__path-value" title={path ?? ''}>
        {display}
      </span>
      <button
        type="button"
        className="settings__button"
        onClick={onOpen}
        disabled={!ready}
      >
        Открыть в Finder
      </button>
    </div>
  );
}

export function Settings(): JSX.Element {
  const {
    preset,
    language,
    exportFolder,
    loaded,
    debugTapTrace,
    jazzAutorecord,
    recordingsDir,
    serverLoaded,
    serverError,
    setPreset,
    setLanguage,
    setExportFolder,
    setDebugTapTrace,
    setJazzAutorecord,
    setRecordingsDir,
  } = useSettingsStore();
  const { caps, error: capsError } = useCapabilities();

  const [bundleState, setBundleState] = useState<'idle' | 'building' | 'done' | 'error'>(
    'idle',
  );
  const [bundleResult, setBundleResult] = useState<DiagnosticBundleResponse | null>(null);
  const [bundleError, setBundleError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const copyTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimeoutRef.current !== null) {
        clearTimeout(copyTimeoutRef.current);
        copyTimeoutRef.current = null;
      }
    };
  }, []);

  const onTapTraceChange = useCallback(
    (e: ChangeEvent<HTMLInputElement>): void => {
      void setDebugTapTrace(e.target.checked);
    },
    [setDebugTapTrace],
  );

  const onJazzAutorecordChange = useCallback(
    (e: ChangeEvent<HTMLInputElement>): void => {
      void setJazzAutorecord(e.target.checked);
    },
    [setJazzAutorecord],
  );

  const onBuildBundle = useCallback(async (): Promise<void> => {
    setBundleState('building');
    setBundleError(null);
    try {
      const resp = await settingsServer.exportDiagnosticBundle();
      setBundleResult(resp);
      setBundleState('done');
    } catch (e: unknown) {
      setBundleError(formatErr(e));
      setBundleState('error');
    }
  }, []);

  const onOpenBundleFolder = useCallback((): void => {
    if (bundleResult === null) return;
    void window.api.openFolder(parentDir(bundleResult.path)).catch(err => {
      console.warn('[Settings] openFolder failed', err);
    });
  }, [bundleResult]);

  const onCopyBundlePath = useCallback((): void => {
    if (bundleResult === null) return;
    // navigator.clipboard is gated on secure-context. Available in dev
    // (vite http://localhost) but may be undefined in packaged Electron
    // (file://). Guard before access to avoid a synchronous TypeError,
    // and wrap the call itself so a transition-time throw still no-ops.
    const writeText = navigator.clipboard?.writeText?.bind(navigator.clipboard);
    if (typeof writeText !== 'function') {
      console.warn('[Settings] navigator.clipboard unavailable; copy skipped');
      return;
    }
    let promise: Promise<void>;
    try {
      promise = writeText(bundleResult.path);
    } catch (err) {
      console.warn('[Settings] clipboard write threw', err);
      return;
    }
    void promise
      .then(() => {
        setCopied(true);
        if (copyTimeoutRef.current !== null) {
          clearTimeout(copyTimeoutRef.current);
        }
        copyTimeoutRef.current = setTimeout(() => {
          copyTimeoutRef.current = null;
          setCopied(false);
        }, COPIED_FEEDBACK_MS);
      })
      .catch(err => {
        console.warn('[Settings] clipboard write failed', err);
      });
  }, [bundleResult]);

  const onPresetChange = useCallback(
    (e: ChangeEvent<HTMLSelectElement>): void => {
      setPreset(e.target.value as Preset);
    },
    [setPreset],
  );

  const onLanguageChange = useCallback(
    (e: ChangeEvent<HTMLSelectElement>): void => {
      setLanguage(e.target.value as Language);
    },
    [setLanguage],
  );

  const onPickFolder = useCallback(async (): Promise<void> => {
    const result = await window.api.showOpenDialog({
      properties: ['openDirectory'],
      defaultPath: exportFolder !== '' ? exportFolder : undefined,
    });
    if (result.canceled || result.filePaths.length === 0) return;
    setExportFolder(result.filePaths[0]);
  }, [exportFolder, setExportFolder]);

  const onClearFolder = useCallback((): void => {
    setExportFolder('');
  }, [setExportFolder]);

  // Recordings folder — server-backed (unlike exportFolder which lives
  // in localStorage). Empty string = backend default. The picker only
  // returns absolute paths; "Очистить" sends "" to reset to default.
  const onPickRecordingsDir = useCallback(async (): Promise<void> => {
    const current = recordingsDir ?? '';
    const result = await window.api.showOpenDialog({
      properties: ['openDirectory'],
      defaultPath: current !== '' ? current : undefined,
    });
    if (result.canceled || result.filePaths.length === 0) return;
    void setRecordingsDir(result.filePaths[0]);
  }, [recordingsDir, setRecordingsDir]);

  const onClearRecordingsDir = useCallback((): void => {
    void setRecordingsDir('');
  }, [setRecordingsDir]);

  if (!loaded) {
    return (
      <section className="settings" role="status">
        <div className="settings__loading">Загрузка настроек…</div>
      </section>
    );
  }

  const modelsDir = caps?.paths.models_dir ?? null;
  const logsDir = caps?.paths.logs_dir ?? null;
  const transcriptsDir = caps?.paths.transcripts_dir ?? null;

  return (
    <section className="settings" aria-label="Настройки">
      <h2 className="settings__title">Настройки</h2>

      <div className="settings__section">
        <h3 className="settings__section-title">Транскрипция</h3>
        <div className="settings__row">
          <label className="settings__label" htmlFor="settings-preset">
            Пресет качества
          </label>
          <select
            id="settings-preset"
            className="settings__control"
            value={preset}
            onChange={onPresetChange}
          >
            {PRESET_OPTIONS.map(p => (
              <option key={p} value={p}>
                {PRESET_LABEL[p]}
              </option>
            ))}
          </select>
        </div>
        <div className="settings__row">
          <label className="settings__label" htmlFor="settings-language">
            Язык
          </label>
          <select
            id="settings-language"
            className="settings__control"
            value={language}
            onChange={onLanguageChange}
          >
            {LANGUAGE_OPTIONS.map(l => (
              <option key={l} value={l}>
                {LANGUAGE_LABEL[l]}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className="settings__section">
        <h3 className="settings__section-title">Модели</h3>
        <ModelManagerPanel embedded />
      </div>

      <div className="settings__section">
        <h3 className="settings__section-title">Запись</h3>
        {!serverLoaded && serverError !== null ? (
          <p className="settings__error" role="status">
            Не удалось получить настройки от backend.
          </p>
        ) : (
          <>
            <div className="settings__row">
              <label
                className="settings__label"
                htmlFor="settings-recordings-dir"
              >
                Папка записей
              </label>
              <div className="settings__folder-controls">
                <input
                  id="settings-recordings-dir"
                  type="text"
                  className="settings__control settings__folder-input"
                  value={recordingsDir ?? ''}
                  placeholder="По умолчанию — папка приложения"
                  readOnly
                />
                <button
                  type="button"
                  className="settings__button"
                  onClick={() => void onPickRecordingsDir()}
                  disabled={!serverLoaded}
                >
                  Выбрать…
                </button>
                {recordingsDir !== null && recordingsDir !== '' && (
                  <button
                    type="button"
                    className="settings__button"
                    onClick={onClearRecordingsDir}
                    disabled={!serverLoaded}
                  >
                    Очистить
                  </button>
                )}
              </div>
            </div>
            <p className="settings__hint">
              Действует только для новых записей. Старые файлы остаются на
              прежнем месте. Если папка будет недоступна в момент записи —
              приложение сообщит об этом и не начнёт запись.
            </p>
          </>
        )}
      </div>

      <div className="settings__section">
        <h3 className="settings__section-title">Экспорт</h3>
        <div className="settings__row">
          <label className="settings__label" htmlFor="settings-export-folder">
            Папка экспортов
          </label>
          <div className="settings__folder-controls">
            <input
              id="settings-export-folder"
              type="text"
              className="settings__control settings__folder-input"
              value={exportFolder}
              placeholder="Запрашивать при экспорте каждый раз"
              readOnly
            />
            <button
              type="button"
              className="settings__button"
              onClick={() => void onPickFolder()}
            >
              Выбрать…
            </button>
            {exportFolder !== '' && (
              <button
                type="button"
                className="settings__button"
                onClick={onClearFolder}
              >
                Очистить
              </button>
            )}
          </div>
        </div>
      </div>

      <div className="settings__section">
        <h3 className="settings__section-title">Папки приложения</h3>
        {capsError ? (
          <p className="settings__error" role="status">
            Не удалось получить пути от backend. Попробуйте перезапустить
            приложение.
          </p>
        ) : (
          <>
            <PathRow label="Модели" path={modelsDir} />
            <PathRow label="Логи" path={logsDir} />
            <PathRow label="Транскрипты" path={transcriptsDir} />
          </>
        )}
      </div>

      <div className="settings__section">
        <h3 className="settings__section-title">Диаризация</h3>
        <div className="settings__info">
          Для загруженных файлов диаризация настраивается в окне
          подтверждения перед транскрибацией. Записи встреч транскрибируются
          автоматически — с диаризацией и автоопределением числа спикеров.
        </div>
      </div>

      <div className="settings__section">
        <h3 className="settings__section-title">Автозапись</h3>
        <div className="settings__row">
          <label
            className="settings__label"
            htmlFor="settings-jazz-autorecord"
          >
            Автозапись встреч Jazz
          </label>
          <input
            id="settings-jazz-autorecord"
            type="checkbox"
            className="settings__checkbox"
            checked={jazzAutorecord ?? true}
            disabled={!serverLoaded}
            onChange={onJazzAutorecordChange}
          />
        </div>
        <p className="settings__hint">
          Запись начинается сама, когда вы входите во встречу Jazz
          (СалютДжаз) — в приложении Jazz или в браузере (Яндекс.Браузер,
          Comet). Остановка записи — всегда вручную. Применяется сразу,
          без перезапуска. При первом срабатывании в браузере macOS
          попросит разрешить TranscriberBackend доступ к браузеру —
          нажмите «Разрешить».
        </p>
      </div>

      <div className="settings__section">
        <h3 className="settings__section-title">Диагностика</h3>

        {!serverLoaded && serverError !== null ? (
          <p className="settings__error" role="status">
            Не удалось получить настройки от backend.
          </p>
        ) : (
          <>
            <div className="settings__row">
              <label
                className="settings__label"
                htmlFor="settings-tap-trace"
              >
                Подробные логи системного звука
              </label>
              <input
                id="settings-tap-trace"
                type="checkbox"
                className="settings__checkbox"
                checked={debugTapTrace ?? false}
                disabled={!serverLoaded}
                onChange={onTapTraceChange}
              />
            </div>
            <p className="settings__hint">
              Применяется сразу, без перезапуска. По умолчанию выключено.
            </p>
            {serverLoaded && serverError !== null && (
              <p className="settings__error" role="status">
                Не удалось сохранить настройку: {serverError}
              </p>
            )}
          </>
        )}

        <div className="settings__row">
          <span className="settings__label">Диагностический архив</span>
          <button
            type="button"
            className="settings__button"
            onClick={() => void onBuildBundle()}
            disabled={bundleState === 'building'}
          >
            {bundleState === 'building'
              ? 'Собираем…'
              : 'Экспортировать диагностический архив'}
          </button>
        </div>

        {bundleState === 'done' && bundleResult !== null && (
          <div className="settings__diagnostic-result">
            <div>
              Файл: <code>{bundleResult.filename}</code>
            </div>
            <div>
              Путь:{' '}
              <code title={bundleResult.path}>{bundleResult.path}</code>
            </div>
            <div>Размер: {formatBytes(bundleResult.size_bytes)}</div>
            <div className="settings__diagnostic-buttons">
              <button
                type="button"
                className="settings__button"
                onClick={onOpenBundleFolder}
              >
                Открыть папку
              </button>
              <button
                type="button"
                className="settings__button"
                onClick={onCopyBundlePath}
              >
                {copied ? 'Скопировано' : 'Скопировать путь'}
              </button>
            </div>
          </div>
        )}

        {bundleState === 'error' && (
          <p className="settings__error" role="status">
            Не удалось собрать архив: {bundleError}
          </p>
        )}
      </div>
    </section>
  );
}
