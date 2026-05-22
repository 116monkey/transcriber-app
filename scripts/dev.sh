#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

export TAP_TRACE=1

PYTHON_BIN="${PYTHON_BIN:-python3.11}"

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "error: $PYTHON_BIN not found in PATH" >&2
  exit 1
fi

exec "$PYTHON_BIN" -u backend/main.py
