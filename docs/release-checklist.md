# Release checklist — TranscriberApp v1

Каждый релиз проходим по этому списку. Ставим галочку только когда
проверка реально сделана, не «по ощущению». Список собран из
`docs/architecture.md` §Release checklist (1185–1206) плюс ручные
проверки из плана фазы 8.

## Сборка и подпись

- [ ] `backend/main.py` начинается с `multiprocessing.freeze_support()`
  (первая исполняемая строка, под `if __name__ == "__main__":`).
- [ ] PyInstaller собран в режиме `onedir`, **не** `onefile`.
  Проверка: `ls dist/TranscriberBackend/` показывает каталог, не один файл.
- [ ] Ad-hoc `codesign --force --deep --sign -` применён и к
  `dist/TranscriberBackend/`, и к итоговой `.app`.
  Проверка: `codesign -dv release/.../TranscriberApp.app | grep Signature=adhoc`.
- [ ] Bundle ID = `com.transcriberapp.desktop` и **совпадает** с
  предыдущим релизом. Проверка:
  `defaults read .../TranscriberApp.app/Contents/Info CFBundleIdentifier`.
- [ ] `entitlements.mac.plist` содержит `com.apple.security.device.audio-input`
  + `cs.disable-library-validation` + `cs.allow-jit` + `cs.allow-unsigned-executable-memory`.
- [ ] ffmpeg в `extraResources`, LGPL-сборка, файл `LGPL-2.1.txt`
  лежит рядом и упомянут в About-странице приложения.
- [ ] Модели Whisper **не** включены в installer
  (`find release -name 'whisper*'` пусто).
- [ ] `requirements.txt` и `package.json` — все версии `==`, ни одного `>=` /
  `^` / `~`. Проверка: `grep -E '[\^~>]=' backend/requirements.txt package.json`.

## Smoke на собранной .app

- [ ] `bash scripts/smoke-test.sh` отрабатывает зелёным на этой машине.
- [ ] Тот же smoke на **чистом тестовом аккаунте macOS**
  (без предустановленных моделей и без выданных TCC-разрешений)
  доходит как минимум до запроса «Скачать модель».
- [ ] В `~/Library/Application Support/TranscriberApp/logs/backend.log`
  в свежей сессии видно `event="phantom_cleanup_done"` и
  `event="ffmpeg_resolved" source="env"` (значит FFMPEG_PATH из
  bundled ffmpeg реально подхвачен).
- [ ] HAL ordering при старте записи соблюдён — `TAP_TRACE=1` показывает
  последовательность: aggregate-create → mic-start → tap-IOProc-start.

## Сценарии работы

- [ ] Запись 60 секунд (онлайн-митинг, dual-channel) → транскрипт
  с метками «Вы» / «Собеседник» → Markdown-экспорт без diarization.
- [ ] Тот же сценарий **без наушников** — leakage filter дропает
  дубликаты L→R; diff между mic raw и mic после фильтра показывает
  удалённые сегменты.
- [ ] Тот же сценарий **в наушниках** — leakage filter ничего не дропает.
- [ ] Запись 60 секунд (in-person mono via mic only) — транскрипт без
  diarization показывает один speaker label `null`.
- [ ] Загрузка mono файла → диаризация ON → транскрипт с метками
  `speaker_1`, `speaker_2`. Пользователь переименовывает в UI →
  Markdown-экспорт использует новые имена.

## Capability probe и model manager

- [ ] `/settings/capabilities` корректно возвращает статус Process Tap,
  ffmpeg (bundled путь), HF/ModelScope-доступности, наличия модели в кэше.
- [ ] При **отсутствии модели** UI показывает ModelManagerPanel с тремя
  путями: HF → ModelScope → manual (см. `docs/model-download-fallback.md`).
- [ ] Diagnostic bundle собирается одной кнопкой из Settings → Diagnostics.

## Ручные проверки фазы 8 (production packaging)

- [ ] **Автозапуск при логине Mac**: в System Settings → General →
  Login Items виден TranscriberApp; после `reboot` приложение
  запускается само, окно скрыто (флаг `openAsHidden`).
- [ ] **Notification под правильным bundle id**: вынудить ошибку записи
  (например, отказать в доступе к микрофону), убедиться, что macOS
  показывает уведомление **от «TranscriberApp»**, а не от «Electron».
- [ ] **Process Tap permission denial**: отозвать Screen Recording в
  Privacy & Security, запустить запись — приложение должно показать
  внятную ошибку (а не зависнуть и не упасть).
- [ ] **TCC reset работает**: `bash scripts/reset-tcc.sh`, перезапустить
  приложение, убедиться, что macOS снова показывает диалог
  «разрешить микрофон».
- [ ] **Cmd+Q корректно**: во время активной записи нажать Cmd+Q —
  recording останавливается graceful, WAV дописан, backend выгружается
  через SIGTERM, .app закрывается без зависших процессов
  (`pgrep -f TranscriberBackend` пусто).

## Иконки и брендинг

- [ ] Иконка `.app` — не дефолтная Electron (положить реальную
  `build/icon.icns` перед релизом).
- [ ] Иконки трея (`assets/tray/*.png`) — реальные, не плейсхолдеры.
- [ ] About-страница содержит атрибуцию ffmpeg LGPL.

## После релиза

- [ ] Тег версии в git: `git tag v0.1.0 && git push --tags`.
- [ ] Скопировать `.app` в архив релизов (S3 / iCloud / куда договорились).
- [ ] Обновить `docs/release-checklist.md`, если что-то всплыло —
  чтобы следующий релиз начинался с уже исправленного списка.
