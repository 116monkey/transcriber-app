#!/bin/bash
# Build the Electron .app bundle. Expects dist/TranscriberBackend/ to
# already exist (created by scripts/build-backend.sh). electron-builder
# packages the renderer build, the electron main bundle, and the
# extraResources listed in package.json -> build.extraResources.
#
# Output: release/mac-arm64/TranscriberApp.app (or release/mac/...,
# depends on electron-builder layout).
set -e
cd "$(dirname "$0")/.."

# --- preflight ---
test -d dist/TranscriberBackend || {
  echo "ERROR: dist/TranscriberBackend/ missing. Run scripts/build-backend.sh first."
  exit 1
}
test -x resources/ffmpeg/ffmpeg || {
  echo "ERROR: resources/ffmpeg/ffmpeg missing or not executable."
  exit 1
}
test -f resources/ffmpeg/LGPL-2.1.txt || {
  echo "ERROR: resources/ffmpeg/LGPL-2.1.txt missing (LGPL attribution)."
  exit 1
}
test -f entitlements.mac.plist || {
  echo "ERROR: entitlements.mac.plist missing."
  exit 1
}

echo "[1/4] Build renderer (Vite)..."
npm run build:renderer
test -f renderer/dist/index.html || {
  echo "ERROR: renderer build did not produce renderer/dist/index.html."
  exit 1
}

echo "[2/4] Build electron main (TypeScript)..."
npm run build:electron
test -f dist/electron/main.js || {
  echo "ERROR: dist/electron/main.js missing after tsc."
  exit 1
}
test -f dist/electron/preload.js || {
  echo "ERROR: dist/electron/preload.js missing after tsc."
  exit 1
}

echo "[3/4] Build app (electron-builder --mac --dir)..."
# --dir = unpacked .app, no dmg/zip — matches package.json mac.target=["dir"].
npx electron-builder --mac --dir

APP_PATH=$(find release -maxdepth 4 -name "TranscriberApp.app" -type d | head -1)
if [ -z "$APP_PATH" ]; then
  echo "ERROR: .app not found under release/"
  ls -la release/ || true
  exit 1
fi
echo "Built: $APP_PATH"

echo "[4/4] Codesign whole .app..."
# Sign with the STABLE local identity when present, else fall back to
# ad-hoc. The stable identity ("TranscriberApp Local Signing", created by
# scripts/create-signing-identity.sh) keeps the code signature — and thus
# the TCC designated requirement — constant across rebuilds, so macOS
# keeps the Microphone / "Screen & System Audio Recording" grants. Ad-hoc
# re-signs with a new hash every build, which silently dropped the System
# Audio Recording grant and broke Process Tap capture (incident 2026-07-27).
# --deep covers the embedded TranscriberBackend onedir, Python.framework
# inside it, all helper apps. --force replaces any prior signature. We DO
# NOT pass --options runtime because hardenedRuntime is disabled
# (package.json mac.hardenedRuntime=false) — adding runtime-options here
# would re-enable hardened load checks and break numba/torch
# unsigned-executable-memory.
SIGN_ID="TranscriberApp Local Signing"
if security find-certificate -c "$SIGN_ID" >/dev/null 2>&1; then
  echo "  signing with stable identity: $SIGN_ID"
  codesign --force --deep --sign "$SIGN_ID" "$APP_PATH"
  codesign -dv --verbose=2 "$APP_PATH" 2>&1 | grep -q "Authority=$SIGN_ID" || {
    echo "ERROR: stable signature not applied on $APP_PATH"
    exit 1
  }
else
  echo "  WARNING: identity '$SIGN_ID' not found — falling back to ad-hoc."
  echo "  TCC permissions will drop on next rebuild. Run"
  echo "  scripts/create-signing-identity.sh to fix this permanently."
  codesign --force --deep --sign - "$APP_PATH"
  codesign -dv --verbose=2 "$APP_PATH" 2>&1 | grep -q 'Signature=adhoc' || {
    echo "ERROR: ad-hoc signature not applied on $APP_PATH"
    exit 1
  }
fi
# Sanity: bundle id must match com.transcriberapp.desktop (TCC stability).
# `defaults read` interprets a non-absolute path as a domain name and
# silently fails; pass through realpath so the script works regardless
# of the CWD electron-builder happens to leave us in.
INFO_PLIST_ABS=$(cd "$(dirname "$APP_PATH/Contents/Info.plist")" && pwd -P)/Info
BID=$(defaults read "$INFO_PLIST_ABS" CFBundleIdentifier)
if [ "$BID" != "com.transcriberapp.desktop" ]; then
  echo "ERROR: bundle id is '$BID', expected com.transcriberapp.desktop"
  exit 1
fi

echo "App built and signed: $APP_PATH"
echo "Bundle id: $BID"
