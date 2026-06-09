#!/bin/bash
# One-shot: build backend → build .app → print the final .app path.
# Does NOT run the smoke test (that's scripts/smoke-test.sh — kept
# separate so the user can re-smoke without rebuilding).
set -e
cd "$(dirname "$0")/.."

echo "============================================================"
echo "TranscriberApp packaging pipeline"
echo "============================================================"

bash scripts/build-backend.sh
echo
bash scripts/build-app.sh
echo

APP_PATH=$(find release -maxdepth 4 -name "TranscriberApp.app" -type d | head -1)
if [ -z "$APP_PATH" ]; then
  echo "ERROR: .app not found under release/ after build-app.sh"
  exit 1
fi

echo "============================================================"
echo "Packaging complete."
echo "App: $APP_PATH"
echo
echo "Next step: bash scripts/smoke-test.sh \"$APP_PATH\""
echo "============================================================"
