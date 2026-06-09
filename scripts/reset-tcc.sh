#!/bin/bash
# Reset macOS TCC entries for the TranscriberApp bundle.
# Use after:
#   - Reinstalling the app and seeing a duplicate row in
#     System Settings → Privacy & Security → Microphone.
#   - Permission prompts silently failing (no dialog appears).
#   - A fresh test account that needs the first-launch flow.
#
# The bundle id is fixed; never change it (CLAUDE.md non-negotiable).
BUNDLE_ID="com.transcriberapp.desktop"

tccutil reset Microphone "$BUNDLE_ID" 2>/dev/null || true
tccutil reset Accessibility "$BUNDLE_ID" 2>/dev/null || true
tccutil reset ListenEvent "$BUNDLE_ID" 2>/dev/null || true
tccutil reset ScreenCapture "$BUNDLE_ID" 2>/dev/null || true

echo "TCC reset done for $BUNDLE_ID."
echo "Quit and re-launch TranscriberApp to re-trigger permission prompts."
