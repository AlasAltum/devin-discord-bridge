#!/usr/bin/env bash
# Fully local Slack E2E suite: no Slack workspace, tokens, AWS or Devin credits.
# It runs the real bridge process and Slack Socket Mode client against an
# in-process fake Slack Web API/websocket server, with the fake Devin CLI.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

py="${PYTHON:-python3.13}"
if ! command -v "$py" >/dev/null; then
  py=python3
fi
"$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
  || { echo "ERROR: Python >= 3.11 is required (or set PYTHON=<path>)." >&2; exit 1; }
[[ -d .venv ]] || "$py" -m venv .venv
.venv/bin/pip install -q -r requirements-dev.txt

exec .venv/bin/python -m pytest tests/e2e_slack -q "$@"
