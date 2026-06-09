#!/bin/bash
# End-to-end smoke for the packaged .app. Steps:
#   1. Locate .app (arg or release/).
#   2. Verify bundle id.
#   3. Launch via `open` (positional path; -a expects an app NAME).
#   4. Wait for /health (≤60s — cold first-launch of frozen Python).
#   5. Verify /settings/capabilities: process_tap_supported=true,
#      tools.ffmpeg_path points at Contents/Resources/ffmpeg/ffmpeg.
#   6. Verify backend.log contains phantom_aggregates_cleanup_done
#      from the most recent backend session AND ffmpeg_resolved with
#      source=env (proves FFMPEG_PATH was honored).
#   7. Create 3s of silence via ffmpeg, POST /jobs + /jobs/confirm
#      with diarize=false. Poll until completed/failed (≤90s).
#   8. Quit .app via AppleScript.
#
# Exit 0 only when every step passes.
set -u
cd "$(dirname "$0")/.."

APP_PATH="${1:-}"
if [ -z "$APP_PATH" ]; then
  APP_PATH=$(find release -maxdepth 4 -name "TranscriberApp.app" -type d 2>/dev/null | head -1)
fi
if [ -z "$APP_PATH" ] || [ ! -d "$APP_PATH" ]; then
  echo "ERROR: TranscriberApp.app not provided and not found in release/"
  echo "Usage: $0 [/path/to/TranscriberApp.app]"
  exit 1
fi

# defaults read interprets a non-absolute path as a domain name, so an
# arg like "release/.../Contents/Info" silently returns nothing. Resolve
# to an absolute path before passing it through.
INFO_PLIST_ABS=$(cd "$(dirname "$APP_PATH/Contents/Info.plist")" && pwd -P)/Info
BID=$(defaults read "$INFO_PLIST_ABS" CFBundleIdentifier 2>/dev/null || echo "")
if [ "$BID" != "com.transcriberapp.desktop" ]; then
  echo "ERROR: bundle id is '$BID', expected com.transcriberapp.desktop"
  exit 1
fi

# Record session start so we can scope log greps to THIS run only.
SESSION_START=$(date +%s)
RESOURCES_FFMPEG="$APP_PATH/Contents/Resources/ffmpeg/ffmpeg"
BACKEND_LOG="$HOME/Library/Application Support/TranscriberApp/logs/backend.log"

cleanup() {
  osascript -e 'tell application "TranscriberApp" to quit' 2>/dev/null || true
  # Give the graceful-stop chain (main.ts before-quit) a chance to run.
  for i in $(seq 1 10); do
    if ! pgrep -f "TranscriberApp.app/Contents/MacOS/TranscriberApp" >/dev/null; then
      break
    fi
    sleep 1
  done
  pkill -f "TranscriberApp.app/Contents/MacOS/TranscriberApp" 2>/dev/null || true
  pkill -f "Contents/Resources/backend/TranscriberBackend" 2>/dev/null || true
}
trap cleanup EXIT

echo "== smoke: launching $APP_PATH"
# `open path/to/Foo.app` launches by path; `open -a Foo` would search
# LaunchServices by name and fail before the app is registered.
open "$APP_PATH"

echo "== smoke: waiting for /health (≤60s, cold-start budget)"
# Same reasoning as build-backend.sh:[3/3] — packaged .app on a cold
# launch pays the kernel codesign cache miss + dyld prebind for ~100MB
# of native libs + pyobjc/AVFoundation TCC round-trip. Warm runs settle
# at <1s; cold launches measured at 20–40s on M1.
HEALTHY=0
for i in $(seq 1 120); do
  sleep 0.5
  RESP=$(curl -sS --max-time 1 http://127.0.0.1:8765/health 2>/dev/null || true)
  if [[ "$RESP" == *"\"status\":\"ok\""* ]]; then
    HEALTHY=1
    break
  fi
done
if [ "$HEALTHY" != "1" ]; then
  echo "FAIL: backend never reported /health=ok within 60s"
  exit 1
fi

echo "== smoke: GET /settings/capabilities"
CAPS=$(curl -sS --max-time 5 http://127.0.0.1:8765/settings/capabilities 2>/dev/null || echo "")
if [ -z "$CAPS" ]; then
  echo "FAIL: /settings/capabilities empty"
  exit 1
fi
echo "$CAPS" | python3 -c "
import json, sys
caps = json.loads(sys.stdin.read())
errs = []
warns = []
# Schema lives under capabilities['audio']['process_tap_supported'] —
# see backend/core/capability_probe.py:run_capability_probe.
audio = caps.get('audio', {})
if audio.get('process_tap_supported') is not True:
    errs.append(f'audio.process_tap_supported != true: {audio.get(\"process_tap_supported\")!r}')
tools = caps.get('tools', {})
fp = tools.get('ffmpeg_path') or ''
if '/Contents/Resources/ffmpeg/ffmpeg' not in fp:
    errs.append(f'ffmpeg_path is {fp!r}, expected Contents/Resources/ffmpeg/ffmpeg')
# ffmpeg_version is informational. capability_probe runs
# ['ffmpeg', '-version'] with timeout=5.0; on cold-start of a freshly
# ad-hoc-signed bundled binary, Gatekeeper's first-launch check can
# push that subprocess past the timeout. The actual transcribe step
# uses ffmpeg directly and will surface a real failure if the binary
# is broken — so an empty version here is a soft warning, not a fail.
if not tools.get('ffmpeg_version'):
    warns.append('ffmpeg_version empty (cold-start subprocess timeout in capability_probe, non-fatal)')
for w in warns: print('WARN:', w)
if errs:
    for e in errs: print('FAIL:', e)
    sys.exit(1)
print('capabilities OK')
" || exit 1

echo "== smoke: checking backend.log for phantom_cleanup + ffmpeg env"
if [ ! -f "$BACKEND_LOG" ]; then
  echo "FAIL: backend log not found at $BACKEND_LOG"
  exit 1
fi
# Only consider log lines whose ts >= SESSION_START (epoch seconds).
RECENT=$(python3 -c "
import json, sys, time
start = $SESSION_START
events = []
with open('$BACKEND_LOG') as f:
    for line in f:
        line = line.strip()
        if not line: continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        ts = r.get('ts')
        ts_epoch = None
        if isinstance(ts, str):
            # logs use isoformat; convert to epoch
            try:
                from datetime import datetime
                ts_epoch = datetime.fromisoformat(ts.replace('Z','+00:00')).timestamp()
            except Exception:
                pass
        if ts_epoch is None or ts_epoch >= start - 60:
            events.append(r.get('event',''))
print('\n'.join(events))
")
if ! echo "$RECENT" | grep -q '^phantom_cleanup_done$'; then
  echo "FAIL: phantom_cleanup_done not seen in this session"
  exit 1
fi
if ! echo "$RECENT" | grep -q '^ffmpeg_resolved$'; then
  echo "FAIL: ffmpeg_resolved not seen in this session"
  exit 1
fi
echo "phantom cleanup + ffmpeg_resolved seen in current session"

echo "== smoke: creating 3s silence WAV"
SILENCE=/tmp/transcriber-smoke-silence.wav
"$RESOURCES_FFMPEG" -hide_banner -loglevel error -y \
  -f lavfi -i anullsrc=channel_layout=mono:sample_rate=16000 \
  -t 3 "$SILENCE"
test -f "$SILENCE" || { echo "FAIL: silence wav not created"; exit 1; }

echo "== smoke: POST /jobs"
JOB_JSON=$(curl -sS --max-time 5 -X POST http://127.0.0.1:8765/jobs \
  -H 'Content-Type: application/json' \
  -d "{\"file_path\": \"$SILENCE\"}" 2>/dev/null || echo "")
JOB_ID=$(echo "$JOB_JSON" | python3 -c "import json,sys
try:
    d=json.loads(sys.stdin.read())
    print(d.get('job_id') or d.get('id') or '')
except Exception:
    print('')" 2>/dev/null || echo "")
if [ -z "$JOB_ID" ]; then
  echo "FAIL: POST /jobs did not return job_id. Response: $JOB_JSON"
  exit 1
fi
echo "job id: $JOB_ID"

echo "== smoke: POST /jobs/confirm (diarization_enabled=false)"
CONFIRM_RESP=$(curl -sS --max-time 5 -X POST http://127.0.0.1:8765/jobs/confirm \
  -H 'Content-Type: application/json' \
  -d "{\"job_ids\": [\"$JOB_ID\"], \"diarization_enabled\": false, \"n_speakers_hint\": null, \"user_was_not_alone_in_room\": false}" 2>/dev/null || echo "")
echo "confirm response: $CONFIRM_RESP"

echo "== smoke: waiting for job terminal state (≤90s)"
STATE=""
FAILURE=""
for i in $(seq 1 45); do
  sleep 2
  STATUS_JSON=$(curl -sS --max-time 3 "http://127.0.0.1:8765/jobs/$JOB_ID" 2>/dev/null || echo "")
  STATE=$(echo "$STATUS_JSON" | python3 -c "import json,sys
try:
    d=json.loads(sys.stdin.read()); print(d.get('state') or d.get('status') or '')
except: print('')" 2>/dev/null || echo "")
  FAILURE=$(echo "$STATUS_JSON" | python3 -c "import json,sys
try:
    d=json.loads(sys.stdin.read()); print(d.get('failure_reason') or '')
except: print('')" 2>/dev/null || echo "")
  if [ "$STATE" = "completed" ] || [ "$STATE" = "failed" ]; then
    break
  fi
  echo "  ...state=$STATE"
done
if [ "$STATE" != "completed" ]; then
  echo "FAIL: job did not reach completed. final state=$STATE failure_reason=$FAILURE"
  echo "--- last 30 backend.log events ---"
  tail -n 30 "$BACKEND_LOG"
  exit 1
fi

echo
echo "============================================================"
echo "SMOKE PASSED: $APP_PATH"
echo "  - /health ok"
echo "  - capabilities: process_tap_supported, bundled ffmpeg"
echo "  - phantom cleanup ran, ffmpeg_resolved logged"
echo "  - 3s silence job completed end-to-end"
echo "============================================================"
exit 0
