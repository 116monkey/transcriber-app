import { useCallback, useEffect, useRef, useState, type JSX } from 'react';
import { backend } from '../api/backendClient';
import type { Capabilities } from '../types/backend';
import './CapabilityStatusBar.css';

/**
 * CapabilityStatusBar — slim system-health strip.
 *
 * Polls GET /settings/capabilities every 30 s. Each chip reflects a single
 * subsystem (macOS, Process Tap, mic permission, ffmpeg, model cache);
 * problematic chips (warning / error) open an inline tooltip on click.
 * Click is intentional (not hover) for trackpad + screen-reader use.
 *
 * Race defense: each poll claims a monotonic seq; only the highest seq
 * that has returned so far is allowed to write to state, so a slow
 * inflight response cannot overwrite a fresher newer one.
 */

const POLL_INTERVAL_MS = 30_000;

type ChipStatus = 'ok' | 'warning' | 'error';
type ChipId = 'macos' | 'tap' | 'mic' | 'ffmpeg' | 'model';

interface Chip {
  id: ChipId;
  label: string;
  status: ChipStatus;
  tooltip: string;
}

function macosChip(c: Capabilities): Chip {
  const { os, audio } = c;
  const label = `macOS ${os.version}`;
  if (!os.is_apple_silicon) {
    return {
      id: 'macos',
      label,
      status: 'error',
      tooltip:
        'Поддерживается только Apple Silicon (M1/M2/M3/…). На Intel приложение не работает.',
    };
  }
  if (!audio.process_tap_supported) {
    return {
      id: 'macos',
      label,
      status: 'warning',
      tooltip:
        'Минимальная версия macOS для Process Tap — 14.2. Запись онлайн-встреч недоступна; очные встречи и загрузка файлов работают.',
    };
  }
  return { id: 'macos', label, status: 'ok', tooltip: '' };
}

function tapChip(c: Capabilities): Chip {
  const ok = c.audio.process_tap_supported;
  return {
    id: 'tap',
    label: 'Process Tap',
    status: ok ? 'ok' : 'error',
    tooltip: ok
      ? ''
      : 'Захват системного звука недоступен. Очные встречи и загруженные файлы — без ограничений.',
  };
}

function micChip(c: Capabilities): Chip {
  const p = c.audio.mic_permission_granted;
  if (p === 'authorized') {
    return { id: 'mic', label: 'Микрофон', status: 'ok', tooltip: '' };
  }
  if (p === 'denied' || p === 'restricted') {
    return {
      id: 'mic',
      label: 'Микрофон',
      status: 'error',
      tooltip:
        'Доступ к микрофону запрещён. Откройте Системные настройки → Конфиденциальность → Микрофон и разрешите TranscriberApp.',
    };
  }
  return {
    id: 'mic',
    label: 'Микрофон',
    status: 'warning',
    tooltip:
      'Разрешение микрофона ещё не запрошено. macOS попросит подтверждение при первой записи.',
  };
}

function ffmpegChip(c: Capabilities): Chip {
  const ok = c.tools.ffmpeg_path !== null;
  return {
    id: 'ffmpeg',
    label: 'ffmpeg',
    status: ok ? 'ok' : 'error',
    tooltip: ok ? '' : 'ffmpeg не найден в PATH. Установите: brew install ffmpeg.',
  };
}

function modelChip(c: Capabilities): Chip {
  const ok = c.asr.model_in_cache;
  return {
    id: 'model',
    label: 'Модель',
    status: ok ? 'ok' : 'error',
    tooltip: ok
      ? ''
      : 'Whisper-модель не загружена. Откройте вкладку «Модели» и скачайте нужный пресет.',
  };
}

function computeChips(c: Capabilities): Chip[] {
  return [macosChip(c), tapChip(c), micChip(c), ffmpegChip(c), modelChip(c)];
}

export function CapabilityStatusBar(): JSX.Element {
  const [caps, setCaps] = useState<Capabilities | null>(null);
  const [openTooltipId, setOpenTooltipId] = useState<ChipId | null>(null);

  const isMountedRef = useRef(true);
  const issuedSeqRef = useRef(0);
  const appliedSeqRef = useRef(0);

  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  const refresh = useCallback(async (): Promise<void> => {
    const mySeq = ++issuedSeqRef.current;
    try {
      const next = await backend.getCapabilities();
      if (!isMountedRef.current) return;
      if (mySeq <= appliedSeqRef.current) return;
      appliedSeqRef.current = mySeq;
      setCaps(next);
    } catch (e) {
      console.warn('[CapabilityStatusBar] getCapabilities failed', e);
    }
  }, []);

  useEffect(() => {
    void refresh();
    const handle = setInterval(() => {
      void refresh();
    }, POLL_INTERVAL_MS);
    return () => clearInterval(handle);
  }, [refresh]);

  // Escape closes the open tooltip; the document listener mounts only
  // while a tooltip is visible to avoid a permanent global handler.
  useEffect(() => {
    if (openTooltipId === null) return;
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setOpenTooltipId(null);
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [openTooltipId]);

  const onChipClick = useCallback((chip: Chip): void => {
    if (chip.status === 'ok') return;
    setOpenTooltipId(prev => (prev === chip.id ? null : chip.id));
  }, []);

  if (caps === null) {
    return (
      <div className="capability-bar capability-bar--loading" role="status">
        Проверка системы…
      </div>
    );
  }

  const chips = computeChips(caps);
  return (
    <div className="capability-bar" role="status" aria-live="polite">
      {chips.map(chip => {
        const isOpen = openTooltipId === chip.id;
        return (
          <div key={chip.id} className="capability-bar__chip-wrap">
            {chip.status === 'ok' ? (
              <span className="capability-bar__chip capability-bar__chip--ok">
                <span className="capability-bar__dot" aria-hidden="true" />
                <span className="capability-bar__label">{chip.label}</span>
              </span>
            ) : (
              <button
                type="button"
                className={`capability-bar__chip capability-bar__chip--${chip.status}`}
                onClick={() => onChipClick(chip)}
                aria-expanded={isOpen}
                aria-haspopup="true"
              >
                <span className="capability-bar__dot" aria-hidden="true" />
                <span className="capability-bar__label">{chip.label}</span>
              </button>
            )}
            {isOpen && (
              <div className="capability-bar__tooltip" role="tooltip">
                {chip.tooltip}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
