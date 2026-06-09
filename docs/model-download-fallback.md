# Загрузка моделей Whisper: три пути

TranscriberApp **не включает модели Whisper в инсталлятор** (это
требование архитектуры: модели большие, лицензии разные, а пользователь
сам выбирает пресет). Модели лежат в стандартном HuggingFace-кэше:

```
~/.cache/huggingface/hub/models--<org>--<name>/snapshots/<rev>/
```

Три модели соответствуют трём пресетам:

| Пресет | Model ID | Размер | Когда выбирать |
|---|---|---|---|
| `fast` | `mlx-community/whisper-small-mlx` | ~970 МБ | быстрый прогон, неважно качество |
| `balanced` (по умолчанию) | `mlx-community/whisper-large-v3-turbo` | ~1.6 ГБ | универсал |
| `max_quality` | `mlx-community/whisper-large-v3-mlx` | ~3.1 ГБ | максимум качества, медленно |

Каждой модели обязательно нужны два файла:
`weights.safetensors` и `config.json`. Если их нет в snapshot-папке —
mlx-whisper не сможет загрузиться.

---

## Путь 1 — автомат через HuggingFace (рекомендованный)

Это путь по умолчанию: открыть **Settings → Models** в приложении и
нажать **«Скачать»** напротив нужного пресета. Под капотом приложение
вызывает `huggingface_hub.snapshot_download` и кладёт файлы прямо в
`~/.cache/huggingface/hub/`.

Когда это работает: при доступе к `huggingface.co` напрямую (без VPN /
блокировок) и со стабильным интернетом.

Когда падает: corporate firewall, region block, rate limit. Логи —
в `~/Library/Application Support/TranscriberApp/logs/backend.log`,
ищите события `event=model_download_error tier=huggingface`.

---

## Путь 2 — полуавтомат через ModelScope

Если HuggingFace недоступен, нажмите **«Попробовать ModelScope»** в той
же панели. Под капотом приложение скачивает тот же snapshot из зеркала
`https://www.modelscope.cn/api/v1/models/<model_id>/repo`.

Где это помогает: регионы, где HF заблокирован, но ModelScope работает
(в первую очередь — РФ, Китай). Тоже без VPN.

Когда падает: если и ModelScope заблокирован — переходите к пути 3.

---

## Путь 3 — ручная выкладка

### Шаг 1: скачайте файлы

Ниже — точные URL по моделям. Скачивайте на любой машине с доступом к
HuggingFace и переносите на целевую через флешку / iCloud / scp.

**balanced (whisper-large-v3-turbo):**
- `https://huggingface.co/mlx-community/whisper-large-v3-turbo/resolve/main/weights.safetensors`
- `https://huggingface.co/mlx-community/whisper-large-v3-turbo/resolve/main/config.json`

**fast (whisper-small-mlx):**
- `https://huggingface.co/mlx-community/whisper-small-mlx/resolve/main/weights.safetensors`
- `https://huggingface.co/mlx-community/whisper-small-mlx/resolve/main/config.json`

**max_quality (whisper-large-v3-mlx):**
- `https://huggingface.co/mlx-community/whisper-large-v3-mlx/resolve/main/weights.safetensors`
- `https://huggingface.co/mlx-community/whisper-large-v3-mlx/resolve/main/config.json`

### Шаг 2: положите в правильную папку

Структура должна быть **точно такая** (HuggingFace cache layout):

```
~/.cache/huggingface/hub/
└── models--mlx-community--whisper-large-v3-turbo/
    └── snapshots/
        └── manual/                ← название папки не важно, важно её существование
            ├── weights.safetensors
            └── config.json
```

Для других моделей замените `mlx-community--whisper-large-v3-turbo` на:
- `mlx-community--whisper-small-mlx`
- `mlx-community--whisper-large-v3-mlx`

Подпапку под `snapshots/` назовите как удобно (например, `manual`).
Главное — чтобы она была одна и в ней лежали оба критичных файла.

### Шаг 3: проверьте sha256

Чтобы убедиться, что файлы не повредились при переносе, сравните
sha256-хэши с теми, что лежат на HF (вкладка **Files → раскрыть файл
→ «sha256»**, или через `git lfs ls-files --size --include="*.safetensors"`).

```bash
shasum -a 256 ~/.cache/huggingface/hub/models--mlx-community--whisper-large-v3-turbo/snapshots/manual/weights.safetensors
shasum -a 256 ~/.cache/huggingface/hub/models--mlx-community--whisper-large-v3-turbo/snapshots/manual/config.json
```

Если хэш отличается — файл повреждён, перекачайте.

### Шаг 4: убедитесь, что приложение видит модель

В **Settings → Models** напротив нужного пресета должен появиться
статус «Установлена». Если не появился — нажмите **«Обновить»** или
перезапустите backend через значок в трее.

---

## Что НЕ нужно делать

- Не кладите модели в произвольную папку и не указывайте путь через env —
  mlx-whisper жёстко ищет в HF cache layout.
- Не смешивайте файлы разных моделей в одной snapshot-папке —
  приложение будет грузить случайный набор и падать на mismatch.
- Не пытайтесь скачать `tokenizer.json` — mlx-whisper использует
  встроенный токенизатор tiktoken, отдельный файл токенизатора в
  репозитории mlx-community **отсутствует** (это не баг, а архитектура).
- Не используйте gated-модели pyannote или whisperX — это против правил
  CLAUDE.md, и приложение их всё равно не загрузит.
