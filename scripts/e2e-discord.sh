#!/usr/bin/env bash
# End-to-end test against the real Discord gateway. Runs the production container image
# locally (no AWS), drives it with a second Discord bot over the REST API.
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
for name in E2E_DRIVER_TOKEN E2E_BRIDGE_TOKEN E2E_CHANNEL_ID DEVIN_CREDENTIAL; do
  [[ -n "${!name:-}" ]] || missing+=("$name")
done
if ((${#missing[@]} > 0)); then
  echo "ERROR: missing: ${missing[*]} (put them in .env.e2e, see README section E2E tests)" >&2
  exit 2
fi
[[ "$E2E_CHANNEL_ID" =~ ^[0-9]+$ ]] || { echo "ERROR: E2E_CHANNEL_ID must be numeric" >&2; exit 2; }

REPO_URL=${E2E_REPO_URL:-https://github.com/octocat/Hello-World.git}
DEVIN_MODEL=${E2E_MODEL:-swe-2-1-high}
IMAGE=${E2E_IMAGE:-devin-bridge:local}

discord_id() { # discord_id <token> — resolves a bot token to its user id, prints nothing else
  curl -fsS -H "Authorization: Bot $1" https://discord.com/api/v10/users/@me 2>/dev/null | jq -r '.id // empty'
}

echo "== resolving bot identities"
DRIVER_ID=$(discord_id "$E2E_DRIVER_TOKEN") || true
BRIDGE_ID=$(discord_id "$E2E_BRIDGE_TOKEN") || true
[[ "$DRIVER_ID" =~ ^[0-9]+$ ]] || { echo "ERROR: Discord rejected the driver bot token" >&2; exit 2; }
[[ "$BRIDGE_ID" =~ ^[0-9]+$ ]] || { echo "ERROR: Discord rejected the bridge bot token" >&2; exit 2; }

if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "== image $IMAGE missing, building (linux/arm64)"
  docker buildx build --platform linux/arm64 --load -t "$IMAGE" .
fi

NAME="devin-bridge-e2e-$$"
cleanup() {
  docker stop "$NAME" >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "== starting the bridge container"
docker run -d --rm --init --name "$NAME" \
  -e DISCORD_BOT_TOKEN="$E2E_BRIDGE_TOKEN" \
  -e DEVIN_CREDENTIAL="$DEVIN_CREDENTIAL" \
  -e DISCORD_ALLOWED_USER_IDS="$DRIVER_ID" \
  -e DISCORD_ALLOWED_BOT_IDS="$DRIVER_ID" \
  -e REPO_URL="$REPO_URL" \
  -e DEVIN_MODEL="$DEVIN_MODEL" \
  "$IMAGE" >/dev/null

echo "== waiting for the Discord gateway connection"
ready=false
for _ in $(seq 1 30); do
  if ! docker inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null | grep -q true; then
    echo "ERROR: bridge container exited during startup; last log lines:" >&2
    docker logs "$NAME" 2>&1 | tail -20 >&2 || true
    exit 1
  fi
  if docker logs "$NAME" 2>&1 | grep -q "connected to Discord"; then
    ready=true
    break
  fi
  sleep 2
done
if ! $ready; then
  echo "ERROR: bridge did not connect to Discord within 60s; last log lines:" >&2
  docker logs "$NAME" 2>&1 | tail -20 >&2 || true
  exit 1
fi

[[ -d .venv ]] || python3.13 -m venv .venv
.venv/bin/pip install -q -r requirements-dev.txt

echo "== running the e2e suite"
export E2E_BRIDGE_ID="$BRIDGE_ID"
set +e
.venv/bin/python -m pytest tests/e2e -q "$@"
status=$?
set -e

if ((status != 0)); then
  echo "== e2e failed; last bridge log lines:" >&2
  docker logs "$NAME" 2>&1 | tail -30 >&2 || true
fi
exit "$status"
