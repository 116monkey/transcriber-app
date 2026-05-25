#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

if [[ -f .venv/bin/activate ]]; then
  # shellcheck source=/dev/null
  source .venv/bin/activate
fi

export TRANSCRIBER_PYTHON="$PWD/.venv/bin/python"

exec npm run dev
