#!/usr/bin/env bash
# Usage: scripts/smoke-test.sh IMAGE [--no-mcp-runtimes]
# Image-content checks always run. --no-mcp-runtimes is for an image built with
# INSTALL_MCP_RUNTIMES=false: it checks that node, pnpm and uv are absent and stops
# before the real Devin check. The real Devin check runs only when
# DEVIN_CREDENTIAL is already exported in the caller's environment.
set -euo pipefail

if [[ $# -lt 1 || $# -gt 2 || ( $# -eq 2 && $2 != --no-mcp-runtimes ) ]]; then
  echo "usage: $0 IMAGE [--no-mcp-runtimes]" >&2
  exit 2
fi
IMAGE=$1
NO_MCP=false
[[ ${2:-} == --no-mcp-runtimes ]] && NO_MCP=true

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
check "import bridge, discord, slack" "imported" "python -c 'import bridge.slack_adapter, discord, slack_sdk, aiohttp; print(\"imported\")'"
check "import bridge.__main__" "imported" "python -c 'import bridge.__main__; print(\"imported\")'"
check "gh version" "gh version" "gh --version"
if $NO_MCP; then
  check "node, pnpm, uv absent" "absent" 'if [ -z "$(command -v node pnpm uv uvx)" ]; then echo absent; fi'
else
  check "node version" "v" "node --version"
  check "pnpm version" "" "pnpm --version"
  check "uv version" "uv " "uv --version"
  check "uvx version" "uvx " "uvx --version"
fi
check "architecture is aarch64" "aarch64" "uname -m"
check "runs as uid 1000" "1000" "id -u"

if $NO_MCP; then
  exit 0
fi
if [[ -z "${DEVIN_CREDENTIAL:-}" ]]; then
  echo "SKIPPED real Devin smoke test (DEVIN_CREDENTIAL not set)"
  exit 0
fi

out=$(docker run --rm --platform linux/arm64 \
  -e DEVIN_CREDENTIAL -e DISCORD_BOT_TOKEN=dummy -e ALLOWED_USER_IDS=1 \
  -e REPO_URL=https://github.com/octocat/Hello-World.git -e DEVIN_MODEL=swe-2-1-high \
  "$IMAGE" devin --model swe-2-1-high --permission-mode bypass \
  --respect-workspace-trust false -p 'Reply with the exact word: READY')
if [[ "$out" != *READY* ]]; then
  echo "FAIL real Devin smoke test (READY not in output)" >&2
  exit 1
fi
echo "ok   real Devin smoke test"
