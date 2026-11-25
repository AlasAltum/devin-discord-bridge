#!/usr/bin/env bash
# Local verification, no AWS calls. Usage: scripts/verify.sh [--docker]
# --docker also builds the linux/arm64 image and runs scripts/smoke-test.sh.
# Python interpreter: ${PYTHON:-python3.13} (must be >= 3.11).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

docker_checks=false
case "${1:-}" in
  "") ;;
  --docker) docker_checks=true ;;
  *) echo "usage: $0 [--docker]" >&2; exit 2 ;;
esac

py="${PYTHON:-python3.13}"
command -v "$py" >/dev/null || { echo "ERROR: Python interpreter '$py' not found. Install Python >= 3.11 or set PYTHON=<path>." >&2; exit 1; }
"$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
  || { echo "ERROR: '$py' is older than Python 3.11. Set PYTHON=<path to python >= 3.11>." >&2; exit 1; }
command -v terraform >/dev/null || { echo "ERROR: terraform not found." >&2; exit 1; }

[[ -d .venv ]] || "$py" -m venv .venv
.venv/bin/pip install -q -r requirements-dev.txt

echo "== pytest"
.venv/bin/python -m pytest -q
echo "== entrypoint tests"
bash tests/test_entrypoint.sh
echo "== terraform fmt"
terraform fmt -check -recursive
for root in bootstrap infra; do
  echo "== terraform validate ($root)"
  terraform -chdir="$root" init -backend=false -input=false >/dev/null
  terraform -chdir="$root" validate
done
echo "== bash -n"
bash -n scripts/*.sh docker/entrypoint.sh

if $docker_checks; then
  docker info >/dev/null 2>&1 || { echo "ERROR: Docker daemon not running. On macOS try: colima start" >&2; exit 1; }
  echo "== docker build (linux/arm64)"
  docker buildx build --platform linux/arm64 --load -t devin-bridge:local .
  echo "== smoke test"
  scripts/smoke-test.sh devin-bridge:local
fi

echo "PASS"
