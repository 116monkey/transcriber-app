#!/bin/bash
# Build the PyInstaller onedir backend, ad-hoc codesign it, and confirm
# it answers /health. Output: dist/TranscriberBackend/ (onedir layout
# with TranscriberBackend binary at the root). Idempotent: cleans on
# every run via --clean --noconfirm.
set -e
cd "$(dirname "$0")/.."

# .venv must already have PyInstaller installed alongside the backend
# requirements. We do NOT auto-install here — package version churn is
# off-limits per CLAUDE.md. If pyinstaller is missing, fail loudly.
if [ ! -x ".venv/bin/python" ]; then
  echo "ERROR: .venv/bin/python missing. Create the venv per docs first."
  exit 1
fi
source .venv/bin/activate

if ! command -v pyinstaller >/dev/null 2>&1; then
  echo "ERROR: pyinstaller not installed in .venv. Install with:"
  echo "  .venv/bin/pip install pyinstaller==6.11.1"
  exit 1
fi

echo "[1/3] PyInstaller build..."
# --workpath lands the intermediate build artefacts in build/ at the
# repo root (default), not inside backend/. --distpath keeps the
# onedir in dist/ at the repo root — required by build-app.sh which
# expects dist/TranscriberBackend/.
pyinstaller --clean --noconfirm \
  --distpath dist \
  --workpath build \
  backend/pyinstaller.spec

BACKEND_DIR="dist/TranscriberBackend"
BACKEND_BIN="$BACKEND_DIR/TranscriberBackend"
if [ ! -d "$BACKEND_DIR" ] || [ ! -x "$BACKEND_BIN" ]; then
  echo "ERROR: build failed — $BACKEND_BIN not found or not executable."
  exit 1
fi

echo "[2/3] Codesign backend onedir..."
# --deep covers the bundled Python.framework, numpy/torch/mlx .so's, etc.
# --force replaces any previous signature when re-building. Prefer the
# stable local identity (see scripts/create-signing-identity.sh and the
# rationale in build-app.sh) so the whole chain is signed consistently;
# fall back to ad-hoc if it isn't set up. The TCC-critical signature is
# the outer .app in build-app.sh — this keeps the standalone backend and
# its health-smoke consistent with it.
SIGN_ID="TranscriberApp Local Signing"
if security find-certificate -c "$SIGN_ID" >/dev/null 2>&1; then
  codesign --force --deep --sign "$SIGN_ID" "$BACKEND_DIR"
  SIGN_CHECK="Authority=$SIGN_ID"
else
  echo "  WARNING: identity '$SIGN_ID' not found — ad-hoc fallback."
  codesign --force --deep --sign - "$BACKEND_DIR"
  SIGN_CHECK="Signature=adhoc"
fi
codesign -dv --verbose=2 "$BACKEND_BIN" 2>&1 | grep -q "$SIGN_CHECK" || {
  echo "ERROR: signature not applied on $BACKEND_BIN"
  exit 1
}

echo "[3/3] Smoke: launch backend, hit /health, kill..."
# Run with FFMPEG_PATH pointing at the bundled ffmpeg in resources/ so
# the spawn replicates what Electron supervisor will do in prod.
# Picked a non-conflicting log dir under build/ — the real backend
# normally logs to ~/Library/Application Support/TranscriberApp/logs.
"$BACKEND_BIN" >build/backend-smoke.log 2>&1 &
BPID=$!

# Up to 60s. Cold first-launch of a freshly built PyInstaller onedir is
# materially slower than warm runs (kernel codesign cache miss, dyld
# library prebind for ~100MB of .so files, pyobjc/AVFoundation TCC
# round-trip). Warm runs settle at <1s; cold can take 20–40s on M1.
# Don't tighten this without measuring on a clean machine.
HEALTH="fail"
for i in $(seq 1 120); do
  sleep 0.5
  RESP=$(curl -sS --max-time 1 http://127.0.0.1:8765/health 2>/dev/null || true)
  if [[ "$RESP" == *"\"status\":\"ok\""* ]]; then
    HEALTH="ok"
    break
  fi
done

# Always tear the child down cleanly before reporting.
kill "$BPID" 2>/dev/null || true
wait "$BPID" 2>/dev/null || true

if [ "$HEALTH" != "ok" ]; then
  echo "ERROR: backend bin did not respond to /health within 30s."
  echo "Last 40 lines of smoke log:"
  tail -n 40 build/backend-smoke.log || true
  exit 1
fi
echo "Backend built, signed, and health-smoked successfully."
echo "Artefact: $BACKEND_DIR"
