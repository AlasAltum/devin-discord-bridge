#!/usr/bin/env bash
# Usage: scripts/smoke-test.sh IMAGE
# Image-content checks always run. The real Devin check runs only when
# DEVIN_CREDENTIAL is already exported in the caller's environment.
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "usage: $0 IMAGE" >&2
  exit 2
fi
IMAGE=$1

check() { # check "name" expected command-in-container
  local name=$1 expected=$2 got
  got=$(docker run --rm --platform linux/arm64 --entrypoint bash "$IMAGE" -c "$3")
  if [[ "$got" != *"$expected"* ]]; then
    echo "FAIL $name (expected '$expected', got '$got')" >&2
    exit 1
  fi
  echo "ok   $name"
}

check "devin version" "" "devin version"
check "import bridge, discord" "imported" "python -c 'import bridge, discord; print(\"imported\")'"
check "architecture is aarch64" "aarch64" "uname -m"
check "runs as uid 1000" "1000" "id -u"

if [[ -z "${DEVIN_CREDENTIAL:-}" ]]; then
  echo "SKIPPED real Devin smoke test (DEVIN_CREDENTIAL not set)"
  exit 0
fi

out=$(docker run --rm --platform linux/arm64 \
  -e DEVIN_CREDENTIAL -e DISCORD_BOT_TOKEN=dummy -e DISCORD_ALLOWED_USER_IDS=1 \
  -e REPO_URL=https://github.com/octocat/Hello-World.git -e DEVIN_MODEL=swe-2-1-high \
  "$IMAGE" devin --model swe-2-1-high --permission-mode bypass \
  --respect-workspace-trust false -p 'Reply with the exact word: READY')
if [[ "$out" != *READY* ]]; then
  echo "FAIL real Devin smoke test (READY not in output)" >&2
  exit 1
fi
echo "ok   real Devin smoke test"
