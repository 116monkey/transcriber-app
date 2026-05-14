# Локальный транскрибатор встреч на macOS Apple Silicon: целевая архитектура v3

## О документе

Эта архитектура — итоговая редакция, в которой целевой план v2 переработан с учётом реального опыта построения близкого по задачам приложения (Meeting Transcriber на macOS) и более раннего проекта (Clipboard Manager на Tk/pyobjc). Источник уроков: документ `macos_audio_ui_lessons.md`. Цель этого документа — отдать его в Claude Code и собрать на его основе устойчивое локальное приложение, не повторяя ошибок предыдущих итераций.

Документ написан так, чтобы быть единственным источником правды для Claude Code: он содержит продуктовые границы, технологический стек, модульную структуру, обязательные правила, готовый `CLAUDE.md`, поэтапный план реализации с промптами и release checklist.

## Ключевые отличия этой версии от v2

1. **Платформа сужена до macOS Apple Silicon (Tahoe 26.4.1+).** Windows и кросс-платформенность вынесены за пределы v1. Это убирает целый пласт сложности: PyAudioWPatch, WASAPI loopback, отдельную сборку Electron под Windows, отдельный CI и тестирование на двух ОС.
2. **CoreAudio Process Tap становится единственным путём захвата системного звука.** BlackHole, Multi-Output Device и любые виртуальные драйверы выкинуты из зависимостей. На macOS 14.2+ нативный `CATapDescription` + private `AudioAggregateDevice` решает задачу без сторонних драйверов и без переключения дефолтного output, а Tahoe 26.4.1 полностью покрывает этот API.
3. **ASR-движок — MLX Whisper, а не faster-whisper.** На Apple Silicon `mlx-whisper` с моделью `mlx-community/whisper-large-v3-turbo` даёт real-time factor ~10× и часовую встречу транскрибирует за 5–8 минут на M2. faster-whisper остаётся хорошим выбором только для NVIDIA CUDA и в этом проекте не используется.
4. **Запись всегда dual-channel: L=mic, R=system.** Это покрывает оба сценария пользователя — и со встроенным микрофоном/колонками, и с наушниками. В наушниках leakage-фильтр работает «вхолостую» и почти ничего не стоит, а без наушников он автоматически чистит акустическую утечку через текстовую дедупликацию и энергетический RMS-фильтр.
5. **Каналы транскрибируются отдельно и мерджатся по timestamps.** В транскрипте сразу появляются две размеченные «дорожки» — «Вы» и «Собеседник», без полноценной диаризации и без HuggingFace-моделей по токену.
6. **Силовая дисциплина зависимостей и пакетирования.** PyInstaller `onedir`, `multiprocessing.freeze_support()` на самой первой строке `main.py`, обязательный ad-hoc `codesign` после каждой сборки, очистка phantom aggregates при старте, отдельный supervisor для backend и пр. — всё это родом из реального опыта, а не теоретических best practices.
7. **Сетевой fallback для скачивания моделей.** HuggingFace по DPI блокируется по SNI и через VPN не всегда работает; ModelScope частично работает; большие файлы всё равно отваливаются. Поэтому в архитектуре есть Model Manager с fallback на ModelScope и ручную выкладку файлов в кэш HF.
8. **Диаризация остаётся out-of-MVP, но не «как страшная штука с HF-токеном».** В Phase 9 описан простой оффлайн-стек на Resemblyzer + Silero VAD + AgglomerativeClustering, без gated-моделей и без интернета. Это сохраняет дисциплину MVP и одновременно фиксирует known-working решение для будущего.

## Продуктовые требования

Приложение должно решать пять задач:

- Локально транскрибировать длинные аудио- и видеозаписи (60–90 минут и больше) без отправки данных в облако.
- Принимать несколько файлов сразу, ставить их в очередь и обрабатывать последовательно без ручного контроля.
- Записывать встречу одной кнопкой — всегда dual-channel (микрофон + системный звук), чтобы покрыть оба сценария: с наушниками и без них.
- Возвращать пользователю транскрипт с двумя «дорожками» («Вы» и «Собеседник»), смерженный по таймкодам, с автоматической очисткой акустической утечки.
- Экспортировать результат в Markdown с таймкодами, метаданными и понятной разметкой собеседников.

Из этого следует жёсткое ограничение: первое приложение не строится как «универсальный AI-комбайн». Оно строится как надёжный локальный desktop-инструмент с предсказуемой записью, предсказуемой транскрибацией и предсказуемым экспортом.

## Границы MVP

### Что входит в MVP

- Локальная загрузка файлов через drag-and-drop.
- Очередь задач (один активный ASR job, одна параллельная preprocessing-задача максимум).
- Запись встречи в dual-channel WAV через CoreAudio Process Tap + sounddevice.
- Раздельная транскрибация двух каналов через MLX Whisper.
- Двухступенчатый leakage-фильтр (текстовая дедупликация + RMS-энергетика).
- Markdown-экспорт с разметкой «Вы»/«Собеседник» и таймкодами.
- Базовые настройки модели, языка, папки сохранения.
- Capability probe, model manager, diagnostic bundle.
- Полностью локальная работа: никаких внешних сетевых вызовов после скачивания моделей.

### Что осознанно исключается из MVP

- Полноценная диаризация спикеров (more than 2). Документировано как Phase 9 на оффлайн-стеке (Resemblyzer + Silero VAD + AgglomerativeClustering).
- Автоматические summaries, chapterization и любые LLM-постобработки.
- Кроссплатформенность (Windows, Linux). Windows — потенциальный Phase 10+, требует отдельной архитектурной итерации.
- Встроенный медиаплеер с перемоткой по сегментам.
- Параллельная транскрибация нескольких файлов на уровне ASR.
- Видеозапись экрана. Захват — только аудио.

Причина дисциплины простая: каждая из этих фич в реальном опыте оказывалась дороже, чем выглядит на бумаге. Пока у нас нет устойчивого ядра, фичи добавлять нельзя.

## Технологический стек

### Языки и фреймворки

- **UI**: Electron + React + TypeScript + Vite. Используется только как desktop shell, IPC и интеграция с системными диалогами. Никакой тяжёлой обработки в renderer или main process.
- **Backend**: Python 3.11 (через python.org, не системный Python) + FastAPI. Поднимается как дочерний процесс Electron через supervisor.
- **ASR**: `mlx-whisper` с моделью `mlx-community/whisper-large-v3-turbo` (quantized int4/int8).
- **VAD**: `silero-vad` — обязательный pre-pass перед Whisper.
- **Аудио (mic)**: `sounddevice` (PortAudio backend) — стабильно работает для обычных input-устройств.
- **Аудио (system tap)**: прямой CoreAudio `IOProc` через собственный модуль `coreaudio_ioproc` на pyobjc-bindings. PortAudio для tap-aggregate НЕ используется — это критично, см. раздел «Захват аудио».
- **macOS native API**: `pyobjc-framework-CoreAudio`, `pyobjc-framework-Cocoa`, `pyobjc-framework-AVFoundation`.
- **Preprocessing**: ffmpeg, поставляется в составе приложения как extraResources (с учётом LGPL).
- **Packaging**: PyInstaller `onedir` для backend, electron-builder для desktop app, ad-hoc `codesign` после каждой сборки.

### Что НЕ используется

- `faster-whisper` и `ctranslate2` — не нужны на Apple Silicon без CUDA.
- BlackHole, Loopback, любые виртуальные аудио-драйверы. На Tahoe Process Tap покрывает всё.
- Multi-Output Device через Audio MIDI Setup — выпилен из старого подхода.
- pyannote и любые gated-модели HuggingFace в MVP.
- Celery, Redis, любые распределённые очереди.
- `overrideredirect` и Tk в принципе — UI делается на Electron/React.

## Целевая архитектура

### Логические модули

Система делится на шесть модулей:

1. **Desktop Shell** — Electron main + preload + renderer UI. Запускает backend через supervisor, проксирует IPC, открывает системные диалоги сохранения.
2. **Backend API** — локальный FastAPI-сервис на `127.0.0.1:8765` для orchestration, job management, экспорта и диагностики.
3. **Capture Service** — CoreAudio Process Tap, AudioAggregateDevice management, mic input, dual-channel WAV writer, phantom aggregate cleanup, HAL trace logging.
4. **ASR Engine** — MLX Whisper wrapper, VAD pre-pass, ffmpeg preprocessing, dual-channel post-processing с leakage-фильтром, transcript schema.
5. **Storage Layer** — локальные каталоги для inputs, recordings, preprocessed, transcripts, exports, logs, cache.
6. **Diagnostics Layer** — capability probe, structured logging, diagnostic bundle, model manager со status и fallback на ModelScope.

### Структура репозитория

```text
transcriber-app/
├── CLAUDE.md
├── README.md
├── package.json
├── electron/
│   ├── main.ts
│   ├── preload.ts
│   ├── backend-supervisor.ts
│   └── ipc/
│       ├── jobs.ts
│       ├── recording.ts
│       ├── export.ts
│       └── diagnostics.ts
├── renderer/
│   └── src/
│       ├── App.tsx
│       ├── components/
│       │   ├── FileQueue.tsx
│       │   ├── Recorder.tsx
│       │   ├── TranscriptView.tsx
│       │   ├── Settings.tsx
│       │   ├── ModelManagerPanel.tsx
│       │   └── DiagnosticsPanel.tsx
│       ├── pages/
│       └── store/
│           ├── appStore.ts
│           ├── queueStore.ts
│           └── recordingStore.ts
├── backend/
│   ├── main.py                     # multiprocessing.freeze_support() ПЕРВОЙ СТРОКОЙ
│   ├── api/
│   │   ├── jobs.py
│   │   ├── recording.py
│   │   ├── export.py
│   │   ├── settings.py
│   │   ├── models.py               # Model Manager: статус, скачивание, fallback
│   │   └── diagnostics.py
│   ├── core/
│   │   ├── config.py
│   │   ├── capability_probe.py
│   │   ├── queue_manager.py
│   │   ├── storage.py
│   │   ├── logging_setup.py        # TAP_TRACE / structured JSON logs
│   │   └── diagnostics.py
│   ├── asr/
│   │   ├── mlx_engine.py
│   │   ├── model_policy.py
│   │   ├── ffmpeg_pipeline.py
│   │   ├── vad.py                  # silero-vad обёртка
│   │   ├── dual_channel.py         # merge + leakage filter
│   │   └── transcript_schema.py
│   ├── capture/
│   │   ├── base.py
│   │   ├── coreaudio_ioproc.py     # прямой CoreAudio IOProc для tap-aggregate
│   │   ├── tap_manager.py          # CATapDescription + AudioAggregateDevice
│   │   ├── mic_stream.py           # sounddevice wrapper
│   │   ├── recorder.py             # координатор start/stop, dual-channel WAV writer
│   │   ├── aggregate_cleanup.py    # удаление phantom aggregates на старте
│   │   └── hal_trace.py            # TAP_TRACE логирование
│   ├── models/                     # NOT shipped; downloaded at first run
│   ├── requirements.txt
│   └── pyinstaller.spec
├── scripts/
│   ├── dev.sh
│   ├── build-backend.sh            # включает codesign --force --deep --sign -
│   ├── build-app.sh                # electron-builder + post-build codesign
│   ├── smoke-test.sh
│   └── reset-tcc.sh                # tccutil reset Microphone/Accessibility/ListenEvent
└── docs/
    ├── architecture.md
    ├── release-checklist.md
    ├── tcc-troubleshooting.md
    ├── model-download-fallback.md
    └── prompts/
```

Такая структура нужна не ради эстетики, а чтобы Claude Code не смешивал захват, ASR, UI и сборку в одном месте. Для vibe coding это критично: чем жёстче модульные границы, тем ниже шанс, что агент случайно сломает работающие части в ходе «небольшого рефакторинга».

## Архитектурные принципы

### 1. Двухпроцессная модель — обязательно

UI и backend живут в разных процессах. Electron никогда не исполняет ASR или захват аудио в main или renderer. Любая heavy-операция — за HTTP-границей backend. Это защищает UI от фризов и делает падение модели или ffmpeg локализованной аварией, а не «всё приложение упало».

### 2. Capture — отдельный домен с собственными правилами

Захват аудио не «ещё одна функция backend». Это отдельный технический слой с тонкой работой с CoreAudio HAL. У него:
- Свой порядок старта потоков (tap setup → mic start → tap IOProc start, никогда наоборот).
- Свой механизм очистки phantom aggregates при запуске backend.
- Своё трассировочное логирование через env-переменную `TAP_TRACE=1`.
- Свой запрет на использование PortAudio/sounddevice для tap-aggregate (только прямой CoreAudio IOProc).

### 3. ASR — последовательный, не параллельный

В MVP — не больше одной активной ASR-задачи одновременно. Параллельная транскрибация нескольких файлов на одном Apple Silicon чаще ухудшает суммарное время и стабильность, потому что MLX-инференс уже хорошо использует Neural Engine и GPU. Конкуренция за память Unified Memory приводит к swap и непредсказуемому замедлению.

### 4. Capabilities first

Backend на старте выполняет capability probe и публикует результат через `GET /settings/capabilities`. Probe определяет:
- Версию macOS (требуется 14.2+, целевая 26.4.1+).
- Поддержку CoreAudio Process Tap.
- Доступность mic через TCC (Privacy → Microphone).
- Наличие ffmpeg в bundle.
- Наличие скачанной модели MLX Whisper в кэше HuggingFace.
- Состояние сети (доступен ли HuggingFace, ModelScope).
- Список phantom aggregates, если они нашлись (после чего они чистятся).

UI работает только с тем, что probe признал доступным. Никакой «магической» кнопки записи, которая работает только в части случаев.

### 5. Packaging-aware design

Архитектура проектируется под будущую упаковку с первого дня. Если решение красиво в dev-режиме, но хрупко в PyInstaller — оно не считается приемлемым. Конкретно это значит:
- `multiprocessing.freeze_support()` стоит первой строкой `backend/main.py`.
- PyInstaller использует `onedir`, а не `onefile`.
- Все версии Python-зависимостей закреплены жёстко.
- Каждая сборка получает ad-hoc `codesign --force --deep --sign -` сразу после `pyinstaller`.
- electron-builder включает packaged backend как `extraResources`.
- Bundle ID стабилен между сборками (иначе TCC создаёт дубликаты).

### 6. Сеть допускается только для скачивания моделей

После скачивания моделей приложение не должно делать ни одного исходящего сетевого вызова. Никакой телеметрии, никаких «check for updates» в фоне без явного действия пользователя. Это даёт пользователю предсказуемое поведение и упрощает debug.

### 7. Транскрипт-схема версионируется с первого релиза

Транскрипт-файлы хранятся в JSON с полем `transcript_version`. Любое расширение схемы (диаризация в Phase 9, summaries в будущем) добавляет поля, но не ломает чтение старых файлов. Это критично для пользователя, у которого со временем накопится архив транскрипций.

## Модуль захвата аудио

### Базовая модель

Один абстрактный интерфейс `Recorder` с одной реализацией: `DualChannelRecorder`. Этот recorder координирует три потока данных:

```python
class Recorder(Protocol):
    def get_status(self) -> RecorderStatus: ...
    def start(self, output_path: Path, mode: RecordingMode) -> None: ...
    def stop(self) -> RecordingResult: ...

class RecordingMode(str, Enum):
    MEETING = "meeting"          # mic + system, dual-channel WAV
    SOLO    = "solo"             # только mic
    SYSTEM  = "system"           # только system tap
```

Дефолт — `MEETING`. Альтернативные режимы — для редких сценариев (надиктовка, запись подкаста для слежения). В UI они спрятаны за «Дополнительно».

### CoreAudio Process Tap: правильный путь

На macOS 14.2+ системный звук захватывается через нативный API:

```python
from CoreAudio import (
    CATapDescription,
    AudioHardwareCreateProcessTap,
    AudioHardwareCreateAggregateDevice,
    kAudioAggregateDeviceUIDKey,
    kAudioAggregateDeviceNameKey,
    kAudioAggregateDeviceIsPrivateKey,
    kAudioAggregateDeviceMainSubDeviceKey,
    kAudioAggregateDeviceTapListKey,
    kAudioSubTapUIDKey,
    kAudioSubTapDriftCompensationKey,
    kAudioAggregateDeviceTapAutoStartKey,
)

desc = CATapDescription.alloc().initStereoGlobalTapButExcludeProcesses_([])
desc.setName_("TranscriberAppTap")
status, tap_id = AudioHardwareCreateProcessTap(desc, None)
tap_uuid = str(desc.UUID().UUIDString())

agg_dict = {
    kAudioAggregateDeviceUIDKey:           f"transcriber-app-tap-{tap_uuid}",
    kAudioAggregateDeviceNameKey:          "Транскрибатор (системный звук)",
    kAudioAggregateDeviceIsPrivateKey:     1,
    kAudioAggregateDeviceMainSubDeviceKey: <UID реального output для clock source>,
    kAudioAggregateDeviceTapListKey: [{
        kAudioSubTapUIDKey:               tap_uuid,
        kAudioSubTapDriftCompensationKey: 0,
    }],
    kAudioAggregateDeviceTapAutoStartKey:  1,
}
```

Преимущества по сравнению с BlackHole-подходом:
- Не переключает дефолтный output устройства.
- Не требует установки сторонних драйверов пользователем.
- Приватный aggregate не виден в System Settings → Sound.
- Нет drift correction артефактов на смене output.

### Запрет на PortAudio для tap-aggregate

Это самое важное и неочевидное правило в этом модуле. Раньше использовался `sd.InputStream(device=aggregate_id)` через PortAudio. Это «отравляет» HAL: следующий `AudioDeviceStart` для любого устройства зависает до получения HID-события (клик/нажатие клавиши). В фоновом приложении без HID это виснет навсегда.

**Правило:**
- Микрофон читается через `sounddevice` (PortAudio) — это работает.
- Tap-aggregate читается ТОЛЬКО через прямой CoreAudio `IOProc`, в собственном модуле `coreaudio_ioproc.py`. Никогда не через PortAudio.

### Обязательный порядок старта потоков

Порядок критичен и не интуитивен:

```
1. Создать tap + aggregate device   (HAL объекты, без IOProc)
2. Открыть mic stream через sounddevice и запустить его
3. Только после этого — запустить IOProc на aggregate (start_capture)
```

Если запустить IOProc раньше, чем mic, HAL входит в состояние, в котором следующий `AudioDeviceStart` для mic зависает до HID. На фоне без HID — навсегда.

Этот порядок должен быть зашит в `Recorder.start()` и не подлежит изменению без явного указания пользователя.

### Phantom aggregates: обязательная очистка

Если процесс упал или был убит `-9`, созданный aggregate device остаётся висеть в системе. Они накапливаются быстро. Поэтому при старте backend выполняется `cleanup_phantom_aggregates()`:

```python
def cleanup_phantom_aggregates():
    """Удаляет aggregates с UID-prefix transcriber-app-tap-*, оставленные предыдущими запусками."""
    for agg in iterate_all_aggregates():
        if agg.uid.startswith("transcriber-app-tap-"):
            AudioHardwareDestroyAggregateDevice(agg.id)
```

Эта функция вызывается на старте `capture_service` ДО любых попыток создать новый tap. Без неё пользователь со временем получит десятки фантомных устройств в системе.

### Dual-channel WAV: L=mic, R=system

Запись всегда стерео:
- Левый канал — моно микрофон (с downmix, если устройство стерео).
- Правый канал — system mixdown (моно сведение стерео tap output).
- Sample rate — 48 kHz native, потом ffmpeg сводит к 16 kHz mono per-channel перед Whisper.

Это даёт несколько важных свойств:
- В наушниках mic ловит только голос пользователя — utility утечки нет, фильтр пустой.
- Без наушников mic ловит и голос пользователя, и эхо собеседника из колонок; sys ловит чистый удалённый голос. Утечка чистится фильтром (см. раздел про dual-channel ASR).
- Раздельная транскрибация каждого канала даёт нам бесплатные «дорожки» для двух участников без полноценной диаризации.
- При смешивании stereo → mono перед Whisper system-канал доминирует, а свой голос теряется. Поэтому смешивание ЗАПРЕЩЕНО на этапе перед ASR. Mixdown — только в финальном экспорте, если когда-нибудь понадобится.

### TAP_TRACE: обязательное трассировочное логирование

Каждый шаг работы с HAL (`AudioHardwareCreateProcessTap`, `AudioHardwareCreateAggregateDevice`, `AudioDeviceStart`, `IOProc` callback'и, `AudioDeviceStop`) логируется с таймстампом, когда переменная окружения `TAP_TRACE=1`. Без этого невозможно отличить «медленно» от «зависло» — а на macOS HAL зависает регулярно и тихо.

В dev-mode `TAP_TRACE=1` включён по умолчанию. В prod-сборке отключён, но включается из Settings → Diagnostics → «Подробные логи захвата».

## Модуль транскрибации

### MLX Whisper как основной движок

На Apple Silicon (M1/M2/M3+) основной движок — `mlx-whisper` с моделью `mlx-community/whisper-large-v3-turbo`. Причины:
- MLX использует Neural Engine + GPU с unified memory нативно.
- `large-v3-turbo` имеет 4 decoder-слоя вместо 32 у обычного `large-v3` — это специально оптимизировано для скорости при сохранении качества.
- Quantized веса от `mlx-community` (int4/int8) занимают мало RAM и считаются быстро.
- Реальный real-time factor: ~10× на M2 для русского.
- Часовая встреча транскрибируется за 5–8 минут на M2.

Минимальный код инференса:

```python
import mlx_whisper

result = mlx_whisper.transcribe(
    str(wav_path),
    path_or_hf_repo="mlx-community/whisper-large-v3-turbo",
    language="ru",
    word_timestamps=True,
)
```

### Профили качества

Несмотря на то, что turbo — наш дефолт, оставляем policy engine для будущей гибкости:

| Preset       | Модель                                         | Сценарий                            |
|--------------|------------------------------------------------|-------------------------------------|
| Fast         | `mlx-community/whisper-small`                  | Слабое железо, быстрый черновик     |
| Balanced     | `mlx-community/whisper-large-v3-turbo` (default) | Основной режим для всех машин       |
| Max Quality  | `mlx-community/whisper-large-v3`               | Когда скорость не важна             |

Дефолт — Balanced. Пользователь может переключиться в Settings.

### VAD перед Whisper — обязательно

Перед Whisper всегда прогоняется `silero-vad`. Это экономит 30–50% времени на встречах с паузами и снижает hallucinations Whisper на тишине:

```python
from silero_vad import load_silero_vad, get_speech_timestamps

vad_model = load_silero_vad()
timestamps = get_speech_timestamps(
    audio_tensor, vad_model,
    sampling_rate=16000,
    min_speech_duration_ms=300,
    min_silence_duration_ms=500,
)
```

Whisper транскрибирует только speech-интервалы. Их timestamps используются для смещения сегментов обратно к оригинальной timeline.

### Preprocessing pipeline

Любой файл — записанный приложением или загруженный пользователем — проходит через ffmpeg:

1. Нормализация контейнера (mp4/mov/webm/mkv/mp3/m4a/wav).
2. Извлечение каждого аудиоканала в отдельный WAV (если исходник стерео L=mic, R=system).
3. Приведение каждого канала к mono 16 kHz WAV.
4. (Опционально) chunking для файлов длиннее 90 минут с overlap 2 секунды. Это внутренняя оптимизация, не пользовательская опция.
5. VAD pre-pass.
6. MLX Whisper.

### Dual-channel post-processing

Это сердце решения для сценария «без наушников». Шаги:

1. **Транскрибируем mic и system отдельно.** Получаем два списка сегментов с timestamps, каждый со своим RMS-энергетическим уровнем (считается из исходного WAV в окне сегмента).
2. **Применяем двухступенчатый leakage-фильтр к mic-каналу:**
   - **Текстовая дедупликация:** нормализуем слова (lowercase, удаление пунктуации). Если такое же слово есть в system-канале в окне ±0.4 сек — это утечка, дроп.
   - **Энергетический фильтр RMS:** если в окне слова `mic_rms < 0.25 * sys_rms` и `sys_rms > 0.04` (порог тишины) — это утечка, дроп. Прямой голос в встроенный mic обычно даёт `mic_rms ≥ sys_rms`. Утечка через колонки — заметно ослабленная.
3. **Мерджим оставшиеся mic-сегменты и все system-сегменты в один диалог,** упорядоченный по `start` timestamp.
4. **Размечаем источники:** mic-сегменты → speaker `"you"`, system-сегменты → speaker `"remote"`.

Что важно понимать: в наушниках mic-канал и так чистый (нет звука из колонок), поэтому фильтр почти ничего не дропает. Фильтр безопасен в обоих сценариях.

Пример упрощённого кода фильтра:

```python
def is_leakage(mic_word, mic_rms, sys_window_words, sys_rms, dt=0.4, k=0.25, q=0.04):
    norm = lambda s: re.sub(r"\W+", "", s.lower())
    n = norm(mic_word.text)
    if any(norm(w.text) == n and abs(w.start - mic_word.start) <= dt for w in sys_window_words):
        return True
    if mic_rms < k * sys_rms and sys_rms > q:
        return True
    return False
```

### Anti-hallucination defaults

Whisper склонен к hallucinations на тишине и фоновых звуках. VAD pre-pass это сильно снижает. Дополнительно:
- `word_timestamps=True` для точного маппинга к leakage-фильтру.
- Conservative `temperature=0.0` + `compression_ratio_threshold=2.4`.
- Repetition penalty (если поддерживается версией mlx-whisper).
- На пустых сегментах после VAD — не вызывать инференс вовсе.

## Очередь и управление задачами

### Не нужен Celery

Приложение локальное и одно-пользовательское. Celery, Redis и любые брокеры добавляют сложность без пользы. Очередь реализуется через `asyncio.Queue` + job registry в SQLite (или JSON-файле как fallback) + один background worker.

### Scheduler с правилами

Внутри queue manager — не тупая FIFO:
- Не более 1 активной ASR-задачи одновременно.
- Не более 1 одновременной preprocessing-задачи (ffmpeg).
- Запись встречи имеет приоритет над batch-транскрибацией. Если идёт запись, новые batch-задачи ждут её окончания.
- После остановки записи созданный файл автоматически попадает в начало очереди транскрибации.

### State machine задачи

```
created → queued → preprocessing → transcribing → post_processing → exporting → completed
                                              ↓
                                          failed
```

`post_processing` нужно отдельно от `transcribing`, потому что dual-channel merge + leakage filter — нетривиальный этап, и при отладке хочется его локализовать.

При любой ошибке задача переходит в `failed` с полем `failure_reason` (`ffmpeg`, `model_load`, `vad`, `transcribe`, `merge`, `export`). Это критично для диагностики через Claude Code и для пользователя.

## Форматы данных и хранение

### Версионируемая схема транскрипта

```json
{
  "transcript_version": 1,
  "job_id": "uuid",
  "source_media": {
    "original_filename": "meeting.mp4",
    "media_type": "video",
    "duration_seconds": 3672.4,
    "sha256": "...",
    "is_dual_channel_recording": true
  },
  "processing": {
    "engine": "mlx-whisper",
    "model_preset": "balanced",
    "model_name": "mlx-community/whisper-large-v3-turbo",
    "device": "apple-silicon",
    "language": "ru",
    "vad": "silero-vad-v5",
    "leakage_filter_applied": true,
    "processing_time_seconds": 522.3
  },
  "segments": [
    {
      "id": 0,
      "start": 0.0,
      "end": 4.3,
      "speaker": "you",
      "text": "Добрый день, начинаем встречу."
    },
    {
      "id": 1,
      "start": 4.5,
      "end": 8.2,
      "speaker": "remote",
      "text": "Да, я подготовил цифры за прошлый квартал."
    }
  ],
  "full_text": "..."
}
```

Поле `speaker` принимает значения `you`, `remote` и (в Phase 9) `speaker_1`, `speaker_2`, ... для полноценной диаризации. Структура расширяема без breaking changes.

### Локальная файловая структура

```text
~/Library/Application Support/TranscriberApp/
├── inputs/               # пользовательские загрузки
├── recordings/           # записи приложения (dual-channel WAV)
├── preprocessed/         # mono 16k WAV per channel
├── transcripts/          # JSON-результаты
├── exports/              # Markdown
├── logs/                 # structured JSON logs, TAP_TRACE
├── cache/                # ffmpeg temp, vad temp
└── diagnostics/          # diagnostic bundles
```

Каталог моделей живёт в стандартном HuggingFace cache:
```
~/.cache/huggingface/hub/models--mlx-community--whisper-large-v3-turbo/
```

Приложение НЕ хранит модели внутри AppSupport, чтобы они переиспользовались, если у пользователя уже есть скачанная модель.

## Экспорт в Markdown

### Целевой формат

```markdown
# Транскрибация: meeting_2026-05-13

- Дата экспорта: 2026-05-13
- Исходный файл: meeting_2026-05-13.wav
- Длительность: 01:01:12
- Язык: ru
- Модель: mlx-community/whisper-large-v3-turbo
- Режим: Balanced
- Тип записи: встреча (микрофон + системный звук)

---

## [00:00:00] Вы
Добрый день, начинаем встречу.

## [00:00:04] Собеседник
Да, я подготовил цифры за прошлый квартал.

## [00:00:09] Вы
Отлично, давайте посмотрим.
```

Метки спикеров (`Вы`, `Собеседник`) применяются только если в источнике был dual-channel recording. Для загруженных пользовательских файлов (одноканальных) метки спикеров не добавляются — выводится просто timestamp и текст. Это явная и предсказуемая логика.

Экспорт выполняется через системный Save Dialog Electron, по умолчанию в папку, заданную в Settings.

## Settings и Capability Probe

### Что определяет capability probe

```json
GET /settings/capabilities
{
  "os": {"name": "macOS", "version": "26.4.1", "is_apple_silicon": true},
  "audio": {
    "process_tap_supported": true,
    "mic_permission_granted": true,
    "default_output_device": "MacBook Pro Speakers",
    "phantom_aggregates_cleaned": 3
  },
  "asr": {
    "engine": "mlx-whisper",
    "model_in_cache": true,
    "model_name": "mlx-community/whisper-large-v3-turbo"
  },
  "tools": {
    "ffmpeg_path": "/Applications/TranscriberApp.app/Contents/Resources/ffmpeg",
    "ffmpeg_version": "6.1"
  },
  "network": {
    "huggingface_reachable": false,
    "modelscope_reachable": true
  }
}
```

### Что настраивает пользователь

В Settings UI:
- **Preset**: Fast / Balanced / Max Quality.
- **Язык**: Auto / RU / EN / другие.
- **Папка экспортов**.
- **Автозапуск транскрибации после остановки записи** (по умолчанию ON).
- **Сохранять промежуточный WAV после preprocessing** (по умолчанию OFF; для отладки можно включить).
- **Подробные логи захвата (TAP_TRACE)** — переключатель для воспроизведения багов.
- **Открыть папку моделей / папку логов / папку транскриптов** — три кнопки, каждая открывает Finder.

Диаризации в Settings нет в MVP. Когда появится в Phase 9 — добавится отдельный пункт с честным предупреждением о точности.

## Загрузка моделей и сетевые fallback

Модели Whisper не входят в installer (это десятки/сотни мегабайт). При первом запуске Model Manager скачивает модель в HuggingFace cache.

### Реалии сетевых ограничений

Опыт показывает, что на части пользовательских сетей (в частности, в РФ) сетевая ситуация такая:
- `huggingface.co`, `hf-mirror.com`, `openaipublic.azureedge.net`, `modelscope.cn` (root) — TLS handshake hangs, DPI блокирует по SNI.
- `www.modelscope.cn` — частично работает на маленькие файлы.
- Большие файлы (250 MB+) через curl/wget отваливаются по timeout даже там, где маленькие проходят.
- VPN не всегда применим (пользователь не может его выключить или, наоборот, может только частично использовать).

### Three-tier стратегия скачивания

Model Manager пробует три пути по очереди:

1. **HuggingFace Hub** — стандартный `huggingface_hub.snapshot_download`. Таймаут 60 сек на handshake.
2. **ModelScope mirror** — попытка через `www.modelscope.cn` (если приложение видит `huggingface.co` недоступным).
3. **Manual placement** — UI показывает пошаговую инструкцию:
   - Скачайте файлы в браузере по таким-то ссылкам.
   - Положите в `~/.cache/huggingface/hub/models--mlx-community--whisper-large-v3-turbo/...`.
   - Нажмите «Проверить кэш».

Manual placement — не «костыль», а часть UX, потому что для части пользователей это единственный рабочий путь. Документ `docs/model-download-fallback.md` описывает это подробно.

### Проверка целостности

Каждая модель имеет ожидаемый sha256 для критичных файлов. После скачивания (любым путём) Model Manager сверяет хеши. Если не совпадают — модель не считается установленной, capability probe сообщает `model_in_cache: false`.

## Надёжность и диагностика

### Backend supervisor

Electron main не «просто запускает Python и надеется на лучшее». Backend supervisor:
- Запускает backend как child process.
- Передаёт env-переменные (включая `TAP_TRACE` в dev).
- Слушает stdout/stderr, пишет в `logs/backend.log`.
- Опрашивает `GET /health` каждые 500 мс при старте.
- Управляет состояниями: `starting`, `warming`, `healthy`, `failed`.
- Делает ровно один controlled retry при первом неуспешном старте.
- Корректно завершает backend при выходе из приложения (SIGTERM, через 5 сек — SIGKILL).
- Корректное завершение критично для CoreAudio: иначе aggregates останутся фантомами.

### Diagnostic bundle

Кнопка `Settings → Diagnostics → Export bundle` собирает архив:

- `app_version.json`, `os_version.json`.
- `capability_probe.json` (свежий).
- `logs/backend.log` (последние N MB).
- `logs/tap_trace.log` (если включён).
- `recent_jobs.json` (последние 20 задач с состоянием и причинами).
- `models_status.json` (что в кэше, какие хеши).
- Список phantom aggregates до и после очистки.

Без этого диагностика через Claude Code (или любую другую помощь) превращается в мучение.

### Structured logging

Все логи backend — структурированные JSON-строки с полями `ts`, `level`, `module`, `event`, `payload`. Это позволяет grep'ать по `event` (`tap_create`, `mic_start`, `ioproc_start`, `transcribe_start`, `merge_complete`, etc.) и потом анализировать в diagnostic bundle.

## Packaging, codesigning, TCC

### PyInstaller backend

- Режим `onedir`, а не `onefile`. `onefile` плохо ведёт себя с AI-библиотеками и медленно стартует из-за разворачивания во временную папку.
- `multiprocessing.freeze_support()` стоит ПЕРВОЙ исполняемой строкой `backend/main.py`. Без этого PyInstaller повторно запускает .app при использовании `multiprocessing` — в menu bar появляется N иконок, и приложение начинает странно себя вести.
- Все hidden imports для `mlx_whisper`, `silero_vad`, `pyobjc-framework-CoreAudio` явно прописаны в `pyinstaller.spec`.

### Ad-hoc codesigning

После каждой сборки .app — обязательная команда:

```bash
codesign --force --deep --sign - /path/to/TranscriberApp.app
```

Без этого macOS считает каждую пересборку новым «клиентом» TCC. Симптомы:
- Несколько дублей `TranscriberApp` в System Settings → Privacy → Microphone / Accessibility.
- Галочка «ON» в TCC не применяется к запущенному бинарю — у него другой signature identity.
- Диалоги запроса разрешений тихо игнорируются.

Стабильный ad-hoc signature даёт consistent TCC identity между сборками.

### Bundle ID

Bundle ID жёстко фиксирован: `com.transcriberapp.desktop`. Не меняется между сборками. Любая смена создаст новые TCC-записи и потребует переподачи разрешений.

### TCC troubleshooting скрипт

`scripts/reset-tcc.sh`:

```bash
#!/bin/bash
BUNDLE_ID="com.transcriberapp.desktop"
tccutil reset Microphone $BUNDLE_ID
tccutil reset Accessibility $BUNDLE_ID
tccutil reset ListenEvent $BUNDLE_ID
echo "TCC reset for $BUNDLE_ID. Restart the app to re-trigger permission prompts."
```

Документ `docs/tcc-troubleshooting.md` объясняет пользователю, когда и зачем запускать.

### electron-builder

- `extraResources` включает: упакованный backend `onedir`, бинарник ffmpeg (LGPL build с прикреплённой атрибуцией), скрипты.
- `mac.identity: "-"` для ad-hoc signing на CI.
- Bundle ID совпадает с тем, что указан выше.
- `entitlements.mac.plist` запрашивает:
  - `com.apple.security.device.audio-input` (мик).
  - В Tahoe для Process Tap дополнительно может потребоваться TCC-разрешение Screen Recording или специальный entitlement — Capture Service в capability probe явно проверяет статус и подсказывает пользователю шаги.

### FFmpeg licensing

Используется LGPL-сборка ffmpeg (не GPL, не proprietary). Поставляется в `extraResources`. В `docs/licenses/ffmpeg.txt` лежит атрибуция и текст LGPL. Это упоминается на странице About приложения.

## Dependency policy

Архитектура исходит из того, что обновления зависимостей опасны. Поэтому:

- **Python**: версии в `requirements.txt` зафиксированы жёстко (`==`). Особое внимание к `mlx-whisper`, `mlx`, `silero-vad`, `pyobjc-*`, `sounddevice`.
- **Node/Electron**: версии в `package.json` — точные (`==`). Electron-версия зафиксирована.
- Любой upgrade — отдельная задача, отдельный smoke test, отдельный release.
- В `CLAUDE.md` явно сказано: Claude Code не «освежает» зависимости в ходе любого рефакторинга. Это самая частая причина сломанных билдов.

## Обновлённый CLAUDE.md

Ниже — содержимое `CLAUDE.md` в корне проекта. Это главный источник правды для Claude Code; всё, что в этом файле — приоритет над любыми «привычками» или «best practices» Claude Code.

```markdown
# Transcriber App — Claude Code Context

## Product Goal
Local desktop app for macOS Apple Silicon (Tahoe 26.4.1+) that records online meetings in dual-channel mode (mic + system audio via CoreAudio Process Tap) and transcribes long audio/video files fully on-device with MLX Whisper.

Primary goals: reliability, privacy, queue processing, markdown export, predictable behavior with and without headphones.

## Target Platform (Non-Negotiable)
- macOS Apple Silicon only.
- Tahoe 26.4.1 as primary target.
- macOS 14.2 as minimum supported (for Process Tap).
- No Windows, no Linux, no Intel Mac support in v1.

## MVP Scope
Included:
- Local file upload (drag-and-drop).
- Queue-based transcription, one active ASR job at a time.
- Dual-channel recording (L=mic, R=system) via CoreAudio Process Tap + sounddevice.
- Separate transcription of mic and system channels, merged by timestamps.
- Two-stage leakage filter (text dedup + RMS energy).
- Markdown export with "Вы"/"Собеседник" labels.
- Capability probe, model manager with HF→ModelScope→manual fallback, diagnostic bundle.

Excluded from MVP:
- Full speaker diarization (more than 2 speakers).
- Summaries, chapterization, any LLM post-processing.
- Cross-platform support (Windows / Linux).
- In-app media player with seek.
- Parallel ASR jobs.
- Video capture.

## Tech Stack
- Desktop shell: Electron + React + TypeScript + Vite.
- Backend: Python 3.11 (python.org, not system) + FastAPI on 127.0.0.1:8765.
- ASR: mlx-whisper with mlx-community/whisper-large-v3-turbo.
- VAD: silero-vad before Whisper, always on.
- Mic capture: sounddevice (PortAudio).
- System capture: direct CoreAudio IOProc, NEVER via PortAudio.
- macOS bindings: pyobjc-framework-CoreAudio, pyobjc-framework-Cocoa, pyobjc-framework-AVFoundation.
- Preprocessing: ffmpeg (LGPL build, in extraResources).
- Packaging: PyInstaller onedir + electron-builder + ad-hoc codesign.

## Non-Negotiable Rules
- Never run heavy ASR in Electron main or renderer process.
- Never open the tap-aggregate device through PortAudio/sounddevice. Use direct CoreAudio IOProc only.
- Never reorder the recording startup sequence. Required: tap+aggregate setup → mic start → tap IOProc start.
- Never skip phantom aggregate cleanup at backend start.
- Never downmix dual-channel recording to mono before per-channel transcription.
- Never bundle Whisper models inside the installer.
- Never change transcript schema without bumping `transcript_version`.
- Never loosen Python or npm dependency pins without explicit instruction.
- Never add diarization to MVP (Resemblyzer/Silero is a Phase 9 plan, not v1).
- Never call out to the network after model download is complete.
- Never change `multiprocessing.freeze_support()` position (must be first executable line of backend/main.py).
- Never change the bundle ID `com.transcriberapp.desktop`.
- Never use BlackHole, Multi-Output Device, Loopback, or any third-party audio driver.

## Architecture
- Electron starts backend through a supervisor with controlled retry on first failure.
- Backend exposes REST API on 127.0.0.1:8765 with /health, /settings/capabilities, /jobs, /recording, /export, /diagnostics.
- Queue allows only one active ASR job and one preprocessing task at a time.
- Recording uses CoreAudio Process Tap with private AudioAggregateDevice.
- Each backend start runs capability probe and phantom aggregate cleanup.
- Diagnostic bundle export is required.

## File Ownership
- electron/: only desktop shell, IPC, backend supervision.
- renderer/: only UI and client-side state.
- backend/api/: HTTP endpoints only.
- backend/asr/: transcription pipeline, VAD, dual-channel merge, leakage filter.
- backend/capture/: capture providers, CoreAudio IOProc, aggregate management.
- backend/core/: storage, config, queue, diagnostics, logging.

## Working Style for Claude Code
1. Always show implementation plan first.
2. Wait for confirmation before editing files.
3. Work module by module, phase by phase.
4. Keep diffs small.
5. Do not refactor unrelated files.
6. Do not "freshen up" dependencies as part of any task.
7. Never silently switch ASR engine from MLX to faster-whisper, even if you "know" a way.
8. Never silently skip ad-hoc codesigning in build scripts.
9. Never silently drop multiprocessing.freeze_support() during refactoring.
10. When unsure about HAL/CoreAudio behavior, ask. Do not invent calls.
```

## Реализация через Claude Code

Поэтапный план. Каждая фаза заканчивается работоспособным состоянием. Не переходи к следующей фазе, пока предыдущая не работает.

### Фаза 1. Capability probe + backend skeleton + phantom cleanup

**Цель:** каркас backend, который умеет стартовать, отвечать healthcheck, чистить phantom aggregates и сообщать о возможностях машины.

**Промпт для Claude Code:**

```text
Создай backend-скелет локального транскрибатора на macOS Apple Silicon (Tahoe 26.4.1+).
Стек: Python 3.11 + FastAPI.

Создай файлы:
- backend/main.py
- backend/core/config.py
- backend/core/capability_probe.py
- backend/core/diagnostics.py
- backend/core/logging_setup.py
- backend/api/settings.py
- backend/api/diagnostics.py
- backend/capture/aggregate_cleanup.py
- backend/capture/hal_trace.py
- backend/requirements.txt

Что должен уметь backend:
- Запускаться на 127.0.0.1:8765.
- Эндпоинт GET /health → {"status": "ok"}.
- Эндпоинт GET /settings/capabilities со схемой из документа архитектуры.
- На старте: cleanup_phantom_aggregates() для удаления HAL aggregate devices с UID-prefix "transcriber-app-tap-".
- Capability probe определяет: версию macOS, поддержку Process Tap (требует 14.2+), наличие mic permission через TCC, путь к ffmpeg в bundle, доступность HuggingFace и ModelScope, наличие модели в кэше HF.
- Логи: structured JSON-строки в logs/backend.log с полями ts, level, module, event, payload.
- Env-переменная TAP_TRACE=1 включает дополнительные HAL-логи в logs/tap_trace.log.

ОБЯЗАТЕЛЬНО:
- multiprocessing.freeze_support() должен быть ПЕРВОЙ исполняемой строкой backend/main.py (до любых импортов и кода).
- Все CoreAudio-вызовы через pyobjc-framework-CoreAudio. Никаких сторонних библиотек.

Ограничения:
- Пока без транскрибации.
- Пока без очереди.
- Пока без записи звука.
- Сначала покажи план файлов, функций и схем JSON-ответов.
- Жди подтверждения перед написанием кода.
```

### Фаза 2. Queue manager + transcript schema + storage

**Цель:** устойчивая модель задач, локальные каталоги и схема транскрипта.

**Промпт для Claude Code:**

```text
Расширь backend и добавь управление заданиями.

Создай:
- backend/core/storage.py
- backend/core/queue_manager.py
- backend/asr/transcript_schema.py
- backend/api/jobs.py

Требования:
- Job state machine: created, queued, preprocessing, transcribing, post_processing, exporting, completed, failed.
- Поле failure_reason при failed: один из ffmpeg, model_load, vad, transcribe, merge, export.
- Один активный ASR job максимум, одна активная preprocessing-задача максимум.
- Очередь через asyncio.Queue, отдельный background worker.
- Запись имеет приоритет: новые batch-задачи ждут окончания записи.
- Версионируемая schema транскрипта по образцу из архитектуры (поле transcript_version=1, source_media, processing, segments с speaker).
- Локальные каталоги создаются в ~/Library/Application Support/TranscriberApp/: inputs, recordings, preprocessed, transcripts, exports, logs, cache, diagnostics.
- Эндпоинты: POST /jobs (создаёт задачу из файла), GET /jobs, GET /jobs/{job_id}.

Ограничения:
- Без настоящей транскрибации (mock возвращает фиктивный transcript).
- Без записи.
- Без UI.
- Сначала покажи план.
```

### Фаза 3. FFmpeg pipeline + MLX Whisper + VAD + Model Manager

**Цель:** реальная транскрибация одного канала, с VAD, MLX и тремя путями скачивания модели.

**Промпт для Claude Code:**

```text
Добавь локальную транскрибацию через MLX Whisper.

Создай или обнови:
- backend/asr/ffmpeg_pipeline.py
- backend/asr/vad.py
- backend/asr/mlx_engine.py
- backend/asr/model_policy.py
- backend/api/models.py
- backend/api/jobs.py (интеграция с MLX)

Требования:
- ffmpeg_pipeline: нормализация контейнера, extract audio, mono 16k WAV. Принимает mp3, wav, m4a, mp4, mov, webm, mkv. Для стерео-WAV умеет извлекать левый и правый каналы отдельно.
- vad: обёртка над silero-vad, возвращает speech timestamps. Параметры min_speech_duration_ms=300, min_silence_duration_ms=500.
- mlx_engine: вызов mlx_whisper.transcribe с моделью mlx-community/whisper-large-v3-turbo, word_timestamps=True, conservative defaults против hallucinations.
- model_policy: пресеты Fast (small), Balanced (large-v3-turbo, default), Max Quality (large-v3).
- API /models:
  - GET /models/status → {installed: [...], missing: [...], network: {hf: bool, modelscope: bool}}
  - POST /models/install {preset} — пробует HF, потом ModelScope, потом возвращает manual_instructions.
  - POST /models/verify — проверка sha256 файлов в кэше.
- VAD pre-pass обязателен перед Whisper. Whisper вызывается только на speech-интервалах.

Ограничения:
- Не добавлять диаризацию.
- Не добавлять dual-channel merge (это Фаза 4).
- Не использовать faster-whisper.
- Не менять queue state model.
- Сначала покажи план.
```

### Фаза 4. Dual-channel pipeline + leakage filter + Markdown export

**Цель:** dual-channel post-processing и финальный экспорт.

**Промпт для Claude Code:**

```text
Добавь dual-channel post-processing и Markdown-экспорт.

Создай или обнови:
- backend/asr/dual_channel.py
- backend/api/export.py
- backend/api/jobs.py (интеграция post_processing шага)

Требования к dual_channel.py:
- Принимает на вход два списка сегментов (mic, system) с word-level timestamps и RMS-окнами.
- Применяет к mic-сегментам двухступенчатый leakage-фильтр:
  1. Текстовая дедупликация: нормализуй слово (lowercase + удаление не-буквенно-цифровых), проверь наличие такого же в system в окне ±0.4 сек → дроп.
  2. Энергетический RMS: если mic_rms < 0.25 * sys_rms И sys_rms > 0.04 → дроп.
- Мерджит выжившие mic-сегменты и все system-сегменты в один список, упорядоченный по start.
- Размечает источники: mic → "you", system → "remote".

Требования к export.py:
- GET /export/{job_id}/markdown → Markdown по формату из архитектуры (с метаданными, таймкодами, метками "Вы"/"Собеседник").
- Если в transcript нет двух источников (загруженный пользователем одноканальный файл) — экспортирует без меток спикеров.
- GET /export/{job_id}/json → исходный JSON transcript.

Интеграция в jobs:
- После transcribing (обоих каналов в dual-режиме) идёт шаг post_processing, в котором dual_channel.merge_and_filter() формирует финальный список segments.
- Для одноканальных файлов post_processing пропускается, segments берутся напрямую из mlx_engine.

Ограничения:
- Без speaker labels для одноканальных файлов.
- Без диаризации.
- Сначала покажи план.
```

### Фаза 5. Electron shell + backend supervisor

**Цель:** desktop shell, стабильно запускающий backend и показывающий его состояние.

**Промпт для Claude Code:**

```text
Создай Electron shell для приложения.

Создай:
- electron/main.ts
- electron/preload.ts
- electron/backend-supervisor.ts
- electron/ipc/jobs.ts
- electron/ipc/diagnostics.ts
- renderer/src/App.tsx
- renderer/src/store/appStore.ts

Требования:
- Backend supervisor запускает backend как child process, ловит stdout/stderr в logs/backend.log.
- Опрос GET /health каждые 500 мс на старте. Состояния UI: starting, warming, healthy, failed.
- Ровно один controlled retry на первый failed-старт.
- На выходе из приложения: SIGTERM backend, через 5 сек — SIGKILL. Это критично, чтобы aggregates не оставались фантомами.
- Preload exposes ТОЛЬКО безопасный API (никакого fs/childProcess в renderer).
- Dev mode запускает Python backend напрямую через python -u backend/main.py.
- Prod mode запускает packaged backend binary из extraResources.
- Передача env: NODE_ENV, TAP_TRACE если включено в Settings.

Ограничения:
- Пока без UI красоты, минимальный layout: статус backend, список задач (mock), кнопки.
- Без записи звука.
- Без drag-and-drop.
- Сначала покажи план.
```

### Фаза 6. File queue UI + transcript viewer + Settings

**Цель:** реальный пользовательский workflow для пакетной транскрибации файлов.

**Промпт для Claude Code:**

```text
Добавь UI для очереди файлов, просмотра транскрипции и настроек.

Создай:
- renderer/src/components/FileQueue.tsx
- renderer/src/components/TranscriptView.tsx
- renderer/src/components/Settings.tsx
- renderer/src/components/ModelManagerPanel.tsx
- renderer/src/store/queueStore.ts

Требования:
- Drag-and-drop файлов (mp3, wav, m4a, mp4, mov, webm, mkv).
- Список заданий с состояниями и progress (poll GET /jobs каждые 1.5 сек).
- TranscriptView показывает сегменты с таймкодами и метками "Вы"/"Собеседник" если применимо.
- Settings: preset (Fast/Balanced/Max Quality), язык (Auto/RU/EN/...), папка экспортов, автозапуск после записи, сохранять промежуточный WAV, TAP_TRACE toggle, ссылки "Открыть папку моделей/логов/транскриптов".
- ModelManagerPanel: показывает статус моделей (installed/missing), кнопка install, при failure HF+ModelScope показывает manual instructions со ссылками и путём в HF cache.
- Экспорт markdown через системный Save Dialog Electron.

Ограничения:
- Не добавлять диаризацию.
- Не добавлять media player.
- Не добавлять запись звука (это Фаза 7).
- Сначала покажи план.
```

### Фаза 7. Capture service + Recorder UI

**Цель:** работающая dual-channel запись со всеми правилами CoreAudio HAL.

**Промпт для Claude Code:**

```text
Добавь dual-channel запись встречи через CoreAudio Process Tap.

Создай:
- backend/capture/base.py
- backend/capture/tap_manager.py
- backend/capture/coreaudio_ioproc.py
- backend/capture/mic_stream.py
- backend/capture/recorder.py
- backend/api/recording.py
- renderer/src/components/Recorder.tsx
- renderer/src/store/recordingStore.ts

Требования к tap_manager.py:
- Создание CATapDescription через initStereoGlobalTapButExcludeProcesses_([]).
- AudioHardwareCreateProcessTap + AudioHardwareCreateAggregateDevice с private=1 и UID-prefix "transcriber-app-tap-".
- Корректное удаление tap+aggregate в stop().

Требования к coreaudio_ioproc.py:
- Прямой CoreAudio IOProc на aggregate device. БЕЗ PortAudio/sounddevice.
- Буфер аудио → WAV writer.

Требования к mic_stream.py:
- sounddevice InputStream для встроенного микрофона.
- Stereo downmix to mono.

Требования к recorder.py (КРИТИЧНО):
- Метод start() выполняет шаги В ТОЧНОМ ПОРЯДКЕ:
  1. tap_manager.setup() — создаёт tap+aggregate, IOProc НЕ стартует.
  2. mic_stream.start() — открывает и стартует mic.
  3. tap_manager.start_ioproc() — только теперь стартует IOProc.
- Любое изменение этого порядка приводит к зависанию HAL.
- Запись пишется как stereo WAV: L=mic mono, R=system mono mixdown. Sample rate 48 kHz native.
- Метод stop(): сначала tap IOProc, потом mic, потом разрушение aggregate.
- HAL_TRACE: каждый шаг логируется через hal_trace с timestamp если TAP_TRACE=1.

API recording.py:
- POST /recording/start {mode: "meeting"|"solo"|"system"} → {recording_id, output_path}.
- POST /recording/stop → {recording_id, file_path, duration_seconds}.
- GET /recording/status → текущее состояние.
- После stop файл автоматически помещается в начало очереди транскрибации.

Recorder.tsx:
- Большая кнопка "Запись встречи" (default mode=meeting).
- Под кнопкой — техническая полоска: tap status, mic status, leakage warning если без наушников.
- Таймер записи.
- Подсказка пользователю: "Записываются твой микрофон и системный звук. Эхо из колонок будет автоматически удалено."

Ограничения:
- Не добавлять screen video capture.
- Не использовать BlackHole или какие-либо виртуальные драйверы.
- Не открывать tap-aggregate через sounddevice (только через прямой IOProc).
- Сначала покажи план.
```

### Фаза 8. Packaging + codesigning + smoke tests

**Цель:** production-ready релизный pipeline с TCC-дисциплиной.

**Промпт для Claude Code:**

```text
Настрой production packaging.

Создай или обнови:
- backend/pyinstaller.spec
- scripts/build-backend.sh
- scripts/build-app.sh
- scripts/smoke-test.sh
- scripts/reset-tcc.sh
- package.json (electron-builder config)
- docs/tcc-troubleshooting.md
- docs/model-download-fallback.md

Требования к pyinstaller.spec:
- Режим onedir.
- Hidden imports: mlx_whisper, silero_vad, all pyobjc-framework-CoreAudio / Cocoa / AVFoundation.
- НЕ включать модели Whisper.
- НЕ включать ffmpeg (он в extraResources electron-builder).

Требования к build-backend.sh:
- pyinstaller backend/pyinstaller.spec.
- ОБЯЗАТЕЛЬНО после pyinstaller: codesign --force --deep --sign - <path-to-onedir>/TranscriberBackend.

Требования к build-app.sh:
- electron-builder.
- extraResources: упакованный backend, ffmpeg LGPL build, документы лицензий.
- mac.identity: "-" для ad-hoc signing.
- bundle id: com.transcriberapp.desktop (НЕ менять).
- ОБЯЗАТЕЛЬНО после electron-builder: codesign --force --deep --sign - <path-to-app>/TranscriberApp.app.
- entitlements.mac.plist запрашивает com.apple.security.device.audio-input.

Требования к smoke-test.sh:
- Запускает упакованный app.
- Проверяет: backend стартует, GET /health возвращает ok, GET /settings/capabilities возвращает корректный JSON, ffmpeg detected, phantom aggregates count cleaned.
- Прогоняет короткий тестовый файл (5–10 сек wav) через POST /jobs и проверяет, что транскрипт создаётся.

Требования к reset-tcc.sh:
- tccutil reset Microphone com.transcriberapp.desktop.
- tccutil reset Accessibility com.transcriberapp.desktop.
- tccutil reset ListenEvent com.transcriberapp.desktop.

docs/tcc-troubleshooting.md описывает пользователю:
- Когда нужен reset (после переустановки, появления дубликатов в Privacy).
- Как запустить reset-tcc.sh из Terminal.

docs/model-download-fallback.md описывает три пути скачивания модели и инструкцию по ручной выкладке в HF cache.

Ограничения:
- Не менять архитектуру runtime.
- Не убирать multiprocessing.freeze_support() из main.py.
- Не убирать phantom aggregate cleanup из старта backend.
- Сначала покажи план.
```

### Фаза 9 (Post-MVP, не делать без явной команды). Speaker diarization

**Цель:** добавить полноценную диаризацию для встреч с 3+ участниками на одном микрофоне, оставаясь полностью offline.

**Заготовка промпта (НЕ запускать в MVP):**

```text
Добавь оффлайн-диаризацию спикеров.

Стек:
- silero-vad (уже есть в проекте) — выделение речи.
- resemblyzer — эмбеддинги голоса, оффлайн, маленькие веса.
- scikit-learn AgglomerativeClustering — кластеризация косинусным расстоянием.

Применяется только к mic-каналу dual-channel записи (для разбиения "you" на нескольких людей в одной комнате) или к загруженным одноканальным файлам.

Не использовать pyannote (gated HF, требует онлайн).
Качество достаточное для 2-5 спикеров; для 10+ предупредить пользователя.

Сначала покажи план.
```

## Release checklist

Перед каждым релизом v1:

- [ ] `backend/main.py` начинается с `multiprocessing.freeze_support()` (первая исполняемая строка).
- [ ] PyInstaller собран в режиме `onedir`, не `onefile`.
- [ ] Ad-hoc `codesign --force --deep --sign -` применён к backend onedir и к финальному .app.
- [ ] Bundle ID `com.transcriberapp.desktop` совпадает с предыдущим релизом.
- [ ] entitlements.mac.plist содержит `com.apple.security.device.audio-input`.
- [ ] ffmpeg в extraResources, LGPL-сборка, текст лицензии и атрибуция приложены.
- [ ] Whisper-модели НЕ включены в installer.
- [ ] smoke-test.sh проходит на чистом тестовом аккаунте macOS (без предустановленных моделей).
- [ ] Phantom aggregates cleanup срабатывает при старте (проверено логами).
- [ ] HAL ordering при старте записи соблюдён (проверено через TAP_TRACE).
- [ ] Запись 60 секунд → транскрипт с двумя метками "Вы"/"Собеседник" → Markdown-экспорт.
- [ ] Тест без наушников: leakage filter дропает дубликаты (видно в diff между mic raw и mic после фильтра).
- [ ] Тест в наушниках: leakage filter ничего не дропает.
- [ ] Capability probe корректно отдаёт статус Process Tap, ffmpeg, моделей, сети.
- [ ] При отсутствии модели UI показывает ModelManagerPanel с тремя путями (HF / ModelScope / manual).
- [ ] Diagnostic bundle собирается одной кнопкой.
- [ ] Dependency versions в `requirements.txt` и `package.json` все `==`, не `>=`.

## Future roadmap (для контекста, не для реализации в v1)

- **Phase 9**: оффлайн-диаризация (Resemblyzer + Silero VAD + AgglomerativeClustering).
- **Phase 10**: Windows-порт (WASAPI loopback, faster-whisper с CUDA). Отдельная архитектурная итерация.
- **Phase 11**: chapterization и краткие summaries (локальная LLM, например Ollama или MLX-LLM, без отправки в облако).
- **Phase 12**: встроенный медиаплеер с перемоткой по сегментам.
- **Phase 13**: совместная работа в команде, sync через iCloud Drive (опционально).

Эти фазы намеренно вне MVP. Они помогают понимать вектор, но не заставляют закладывать сложность сейчас.

## Финальные рекомендации

Главная идея этой архитектуры — сократить неопределённость и взять только те решения, которые уже доказали свою работоспособность в реальных проектах на macOS Apple Silicon. Каждый элемент опирается либо на проверенный опыт (`macos_audio_ui_lessons.md`), либо на чёткое продуктовое требование пользователя.

Ключевые антипаттерны, которых архитектура избегает:

- «Универсальный» захват системного звука для всех ОС и версий macOS. У нас один путь: CoreAudio Process Tap на macOS 14.2+, целевой Tahoe.
- «Один ASR-движок на всё». У нас MLX на Apple Silicon. faster-whisper не нужен.
- «Сначала запишем как-нибудь, потом разберёмся с эхом». У нас dual-channel + двухступенчатый leakage filter с первого дня.
- «PyInstaller разберётся». У нас onedir, freeze_support, ad-hoc codesign и стабильный bundle ID — обязательные элементы, а не «детали сборки».
- «Скачаем модели и всё будет хорошо». У нас three-tier стратегия (HF → ModelScope → manual cache) с реалистичной оценкой того, что HF может быть недоступен.
- «Диаризация — это страшно, давайте уберём». У нас она убрана из MVP, но Phase 9 заранее спроектирована на оффлайн-стеке без HF-токенов.

Когда отдаёшь этот документ в Claude Code, делай это пофазно. Не загружай весь документ как «сделай всё». Передавай Phase 1 → ждёшь plan и согласовываешь → разрешаешь имплементацию → проверяешь smoke test → только после этого Phase 2. Это в десятки раз снижает риск, что агент сделает «один большой коммит», который потом невозможно разобрать.

И последнее: `CLAUDE.md` в корне проекта — самый важный файл. Если что-то в нём противоречит твоим текущим инструкциям или «привычкам» агента, приоритет всегда у `CLAUDE.md`. Это работает и для людей, и для Claude Code.
