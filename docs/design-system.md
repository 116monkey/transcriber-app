# Design System (Phase 6a)

## Philosophy

- Native macOS feel. Системный шрифт через `-apple-system` stack.
- Никаких UI-библиотек. Plain CSS + CSS variables.
- Light mode — дефолт (стандарт macOS), dark mode переключается через `prefers-color-scheme: dark`. Это даёт корректный fallback в edge-cases (старые webview, headless, окружения без preference): light-пользователь увидит привычный light, dark-пользователь — непривычный, но читаемый light, а не насильно тёмное окно.
- Токены описывают роли, а не сырой цвет. Компоненты ссылаются только на роли.
- Минимальная палитра. Не расширять без отдельного обсуждения.
- Никаких хардкод-hex значений внутри компонентов — только `var(--token)`.

## Color tokens

### Surface / text

| Token | Dark | Light | Usage |
|---|---|---|---|
| `--color-bg` | `#1e1e1e` | `#ffffff` | App background |
| `--color-surface` | `#2a2a2a` | `#f5f5f7` | Карточки, панели, кнопки |
| `--color-surface-elev` | `#333333` | `#ffffff` | Hover, модалки |
| `--color-border` | `#3a3a3a` | `#d2d2d7` | Разделители, рамки инпутов |
| `--color-text` | `#eaeaea` | `#1d1d1f` | Основной текст |
| `--color-text-muted` | `#999999` | `#6e6e73` | Вторичный текст, подсказки |
| `--color-text-disabled` | `#666666` | `#a1a1a6` | Disabled |
| `--color-text-on-accent` | `#ffffff` | `#ffffff` | Текст на цветных фонах |

### State / accent

| Token | Dark | Light | Usage |
|---|---|---|---|
| `--color-accent` | `#0a84ff` | `#007aff` | Primary кнопка, ссылки |
| `--color-success` | `#3aa676` | `#34a853` | `completed`, healthy |
| `--color-danger` | `#cc4b4b` | `#d93f3f` | `failed`, ошибки |
| `--color-warning` | `#ff9f0a` | `#ff9500` | `transcribing`, `diarization` |
| `--color-info` | `#4a9eff` | `#0a84ff` | `preprocessing`, info hints |
| `--color-pending` | `#bf5af2` | `#af52de` | `awaiting_confirmation` |
| `--color-neutral` | `#888888` | `#86868b` | `queued`, idle |

`--color-success` и `--color-danger` (dark) совпадают с уже использующимися значениями в `App.tsx` (StatusBadge), чтобы существующая палитра осталась консистентной.

## Job state → color mapping

| State | Token | Подпись (UI) |
|---|---|---|
| `awaiting_confirmation` | `--color-pending` | Ожидает подтверждения |
| `queued` | `--color-neutral` | В очереди |
| `preprocessing` | `--color-info` | Подготовка |
| `transcribing` | `--color-warning` | Транскрибация |
| `diarization` | `--color-warning` | Диаризация |
| `post_processing` | `--color-info` | Постобработка |
| `exporting` | `--color-info` | Экспорт |
| `completed` | `--color-success` | Готово |
| `failed` | `--color-danger` | Ошибка |
| `cancelled` | `--color-text-muted` | Отменено |

## Spacing

| Token | Value |
|---|---|
| `--space-1` | `4px` |
| `--space-2` | `8px` |
| `--space-3` | `12px` |
| `--space-4` | `16px` |
| `--space-5` | `24px` |
| `--space-6` | `32px` |
| `--space-7` | `48px` |

## Radius

| Token | Value |
|---|---|
| `--radius-sm` | `4px` |
| `--radius-md` | `6px` |
| `--radius-lg` | `10px` |
| `--radius-pill` | `999px` |

## Typography

| Token | Value |
|---|---|
| `--font-family` | `-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif` |
| `--font-family-mono` | `ui-monospace, "SF Mono", Menlo, Monaco, "Cascadia Mono", monospace` |
| `--font-size-xs` | `11px` |
| `--font-size-sm` | `12px` |
| `--font-size-md` | `13px` |
| `--font-size-lg` | `15px` |
| `--font-size-xl` | `18px` |
| `--font-weight-regular` | `400` |
| `--font-weight-medium` | `500` |
| `--font-weight-semibold` | `600` |
| `--line-height-tight` | `1.3` |
| `--line-height-normal` | `1.5` |

## Shadow

| Token | Dark | Light |
|---|---|---|
| `--shadow-sm` | `0 1px 2px rgba(0,0,0,0.4)` | `0 1px 2px rgba(0,0,0,0.06)` |
| `--shadow-md` | `0 4px 12px rgba(0,0,0,0.5)` | `0 4px 12px rgba(0,0,0,0.08)` |

## Z-index

| Token | Value |
|---|---|
| `--z-base` | `0` |
| `--z-card` | `10` |
| `--z-overlay` | `100` |
| `--z-modal` | `1000` |

## Component guidelines

- Использовать только токены. Не хардкодить hex в CSS компонентов.
- Композиция через class names. Inline-styles — только для редких one-off позиционных правок.
- Focus: `outline: 2px solid var(--color-accent); outline-offset: 2px` на `:focus-visible`.
- Анимации короткие (≤200ms), `ease-out`.
- Существующий `App.tsx` (Phase 5) пока использует inline-цвета. Миграция на токены — отдельным шагом в коммите #9 (App.tsx wire); до этого момента компоненты могут визуально жить на хардкоде, но новые файлы (компоненты #5–#8) обязаны использовать токены.
