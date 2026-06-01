import { useCallback, type ChangeEvent, type JSX } from 'react';
import {
  useSettingsStore,
  type Language,
  type Preset,
} from '../store/settingsStore';
import { useCapabilities } from '../hooks/useCapabilities';
import './Settings.css';

/**
 * Settings — local preferences panel.
 *
 * State source: useSettingsStore (preset, language, exportFolder,
 * persisted to localStorage). Read-only paths come from useCapabilities
 * (single-shot GET /settings/capabilities).
 *
 * Diarization is intentionally absent — it is a per-job decision,
 * configured in ConfirmationCard, never a global setting.
 *
 * Mount in App.tsx is wired in a later commit; this file owns no
 * routing decisions.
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
    setPreset,
    setLanguage,
    setExportFolder,
  } = useSettingsStore();
  const { caps, error: capsError } = useCapabilities();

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
          Диаризация настраивается перед каждой транскрибацией, не глобально.
          Включить её можно в окне подтверждения после загрузки файла или
          остановки записи.
        </div>
      </div>
    </section>
  );
}
