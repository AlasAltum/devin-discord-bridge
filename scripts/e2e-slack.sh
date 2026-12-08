#!/usr/bin/env bash
# End-to-end test against the real Slack Web API and Socket Mode. Runs the production
# container image locally (no AWS), drives it with a second Slack bot over the Web API.
# Secrets come from .env.e2e (git-ignored) or the environment. Never prints secrets.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

if [[ -f .env.e2e ]]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env.e2e
  set +a
fi

missing=()
for name in E2E_SLACK_DRIVER_TOKEN E2E_SLACK_BRIDGE_BOT_TOKEN E2E_SLACK_BRIDGE_APP_TOKEN E2E_SLACK_CHANNEL_ID DEVIN_CREDENTIAL; do
  [[ -n "${!name:-}" ]] || missing+=("$name")
done
if ((${#missing[@]} > 0)); then
  echo "ERROR: missing: ${missing[*]} (put them in .env.e2e, see README section E2E tests)" >&2
  exit 2
fi
[[ "$E2E_SLACK_CHANNEL_ID" =~ ^[A-Za-z0-9]+$ ]] || { echo "ERROR: E2E_SLACK_CHANNEL_ID must be a Slack channel ID" >&2; exit 2; }

REPO_URL=${E2E_REPO_URL:-https://github.com/octocat/Hello-World.git}
DEVIN_MODEL=${E2E_MODEL:-swe-2-1-high}
IMAGE=${E2E_IMAGE:-devin-bridge:local}

slack_identity() { # slack_identity <token> — prints "<user_id> <bot_id> <team_id>", nothing secret
  curl -fsS -H "Authorization: Bearer $1" https://slack.com/api/auth.test 2>/dev/null \
    | python3 -c 'import json,sys; d=json.load(sys.stdin); print(str(d.get("user_id") or ""), str(d.get("bot_id") or ""), str(d.get("team_id") or ""))'
}

echo "== resolving Slack app identities"
read -r DRIVER_USER DRIVER_BOT DRIVER_TEAM <<<"$(slack_identity "$E2E_SLACK_DRIVER_TOKEN")" || true
read -r BRIDGE_USER BRIDGE_BOT BRIDGE_TEAM <<<"$(slack_identity "$E2E_SLACK_BRIDGE_BOT_TOKEN")" || true
[[ "$DRIVER_USER" =~ ^U[A-Za-z0-9]+$ ]] || { echo "ERROR: Slack rejected the driver bot token" >&2; exit 2; }
[[ "$BRIDGE_USER" =~ ^U[A-Za-z0-9]+$ ]] || { echo "ERROR: Slack rejected the bridge bot token" >&2; exit 2; }
[[ -z "$DRIVER_TEAM" || -z "$BRIDGE_TEAM" || "$DRIVER_TEAM" == "$BRIDGE_TEAM" ]] \
  || { echo "ERROR: driver and bridge apps are installed in different Slack workspaces" >&2; exit 2; }

if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "== image $IMAGE missing, building (linux/arm64)"
  docker buildx build --platform linux/arm64 --load -t "$IMAGE" .
fi

NAME="devin-bridge-slack-e2e-$$"
cleanup() {
  docker stop "$NAME" >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "== starting the bridge container"
docker run -d --rm --init --name "$NAME" \
  -e BRIDGE_PLATFORM=slack \
  -e SLACK_BOT_TOKEN="$E2E_SLACK_BRIDGE_BOT_TOKEN" \
  -e SLACK_APP_TOKEN="$E2E_SLACK_BRIDGE_APP_TOKEN" \
  -e DEVIN_CREDENTIAL="$DEVIN_CREDENTIAL" \
  -e SLACK_ALLOWED_USER_IDS="$DRIVER_USER,$DRIVER_BOT" \
  -e SLACK_ALLOWED_BOT_IDS="$DRIVER_USER,$DRIVER_BOT" \
  -e SLACK_ALLOWED_TEAM_IDS="$DRIVER_TEAM" \
  -e REPO_URL="$REPO_URL" \
  -e DEVIN_MODEL="$DEVIN_MODEL" \
  "$IMAGE" >/dev/null

echo "== waiting for the Slack Socket Mode connection"
ready=false
for _ in $(seq 1 30); do
  if ! docker inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null | grep -q true; then
    echo "ERROR: bridge container exited during startup; last log lines:" >&2
    docker logs "$NAME" 2>&1 | tail -20 >&2 || true
    exit 1
  fi
  if docker logs "$NAME" 2>&1 | grep -q "connected to Slack"; then
    ready=true
    break
  fi
  sleep 2
done
if ! $ready; then
  echo "ERROR: bridge did not connect to Slack within 60s; last log lines:" >&2
  docker logs "$NAME" 2>&1 | tail -20 >&2 || true
  exit 1
fi

py=python3.13
command -v python3.13 >/dev/null || py=python3
[[ -d .venv ]] || "$py" -m venv .venv
.venv/bin/pip install -q -r requirements-dev.txt

echo "== running the Slack e2e suite"
export E2E_SLACK_BRIDGE_USER_ID="$BRIDGE_USER"
export E2E_SLACK_BRIDGE_BOT_ID="$BRIDGE_BOT"
export E2E_SLACK_DRIVER_USER_ID="$DRIVER_USER"
set +e
.venv/bin/python -m pytest tests/e2e/test_slack_bridge.py -q "$@"
status=$?
set -e

if ((status != 0)); then
  echo "== e2e failed; last bridge log lines:" >&2
  docker logs "$NAME" 2>&1 | tail -30 >&2 || true
fi
exit "$status"
