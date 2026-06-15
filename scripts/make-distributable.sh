#!/bin/bash
# Pack an already-built TranscriberApp.app into a zip for narrow,
# non-commercial sharing. Does NOT rebuild, re-sign, or notarize —
# expects scripts/package-all.sh to have produced release/.../TranscriberApp.app
# with a valid ad-hoc signature already.
#
# Output: distribution/TranscriberApp-share.zip + a staging folder
# distribution/TranscriberApp/ with the .app and УСТАНОВКА.txt.
set -e
cd "$(dirname "$0")/.."

echo "============================================================"
echo "TranscriberApp distributable packaging"
echo "============================================================"

# --- locate built .app ---
APP=$(find release -name "TranscriberApp.app" -maxdepth 3 | head -1)
if [ -z "$APP" ]; then
  echo "ERROR: TranscriberApp.app not found under release/."
  echo "Run ./scripts/package-all.sh first."
  exit 1
fi
echo "Found app: $APP"

# --- prepare clean staging ---
STAGING="distribution/TranscriberApp"
ZIP="distribution/TranscriberApp-share.zip"

rm -rf distribution
mkdir -p "$STAGING"

# --- copy .app via ditto to preserve symlinks, resource forks, ad-hoc signature ---
echo "Copying .app via ditto..."
ditto "$APP" "$STAGING/TranscriberApp.app"

# --- write user-facing install instructions (UTF-8, Russian) ---
echo "Writing УСТАНОВКА.txt..."
cat > "$STAGING/УСТАНОВКА.txt" <<'EOF'
Установка TranscriberApp (только macOS на Apple Silicon, Tahoe 26 и новее)

1. Распакуй архив двойным кликом — появится папка TranscriberApp.
2. Перетащи TranscriberApp.app в папку «Программы» (Applications).
3. Открой Терминал: Spotlight (Cmd+Space) → набери «Терминал» → Enter.
4. Скопируй строку ниже, вставь в Терминал, нажми Enter:

   xattr -rd com.apple.quarantine /Applications/TranscriberApp.app

5. Готово. Запускай через Spotlight (Cmd+Space → «TranscriberApp»)
   или двойным кликом в «Программах».

При первом запуске приложение попросит доступ к Микрофону и к Записи
экрана (Screen Recording). Разреши оба — без Записи экрана не будет
писаться системный звук собеседника.

Если на шаге 4 Терминал ответит «Permission denied»:
System Settings → Privacy & Security → Full Disk Access → включи Терминал,
затем повтори шаг 4.
EOF

# --- zip the staging folder ---
echo "Zipping staging folder via ditto..."
ditto -c -k --sequesterRsrc --keepParent "$STAGING" "$ZIP"

# --- report ---
echo
echo "============================================================"
echo "Distributable ready."
echo "Zip:  $ZIP"
echo "Size: $(du -h "$ZIP" | cut -f1)"
echo "============================================================"
