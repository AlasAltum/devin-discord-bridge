#!/usr/bin/env bash
# Tests docker/entrypoint.sh with a stub `python` and a pre-made .git directory.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENTRYPOINT="$ROOT/docker/entrypoint.sh"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

mkdir -p "$TMP/bin"
printf '#!/bin/sh\necho STUB\n' >"$TMP/bin/python"
chmod +x "$TMP/bin/python"

failures=0
check() { # check "name" command...
  local name=$1
  shift
  if "$@"; then echo "ok   $name"; else echo "FAIL $name"; failures=$((failures + 1)); fi
}

new_env() { # new_env NAME: fresh DATA_DIR/HOME with a fake clone
  DATA_DIR="$TMP/$1/data"
  HOME="$DATA_DIR/home"
  mkdir -p "$DATA_DIR/workspace/repo/.git" "$HOME"
}

# run_ep [VAR=value ...]: valid env overridden/extended by args; sets OUT, ERR, RC.
run_ep() {
  OUT="" ERR="" RC=0
  OUT=$(env -i PATH="$TMP/bin:$PATH" DATA_DIR="$DATA_DIR" HOME="$HOME" \
    GIT_CONFIG_GLOBAL="$HOME/.gitconfig" \
    DISCORD_BOT_TOKEN=fake_discord DEVIN_CREDENTIAL=fake_credential_value \
    DISCORD_ALLOWED_USER_IDS=1,2 REPO_URL=https://example.com/o/r.git \
    DEVIN_MODEL=swe-2-1-high "$@" "$ENTRYPOINT" python 2>"$TMP/err") || RC=$?
  ERR=$(cat "$TMP/err")
}

mode_of() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }

# Missing variables: each one is named.
for var in DISCORD_BOT_TOKEN DEVIN_CREDENTIAL DISCORD_ALLOWED_USER_IDS REPO_URL DEVIN_MODEL; do
  new_env "missing_$var"
  run_ep "$var="
  check "missing $var rejected and named" bash -c '[[ $1 -ne 0 && $2 == *"ERROR: missing required env var(s):"*"$3"* ]]' _ "$RC" "$ERR" "$var"
done
new_env missing_all
OUT=$(env -i PATH="$TMP/bin:$PATH" "$ENTRYPOINT" python 2>&1) && RC=0 || RC=$?
check "no env: exit 1 naming every var" bash -c '[[ $1 -eq 1 ]]; for v in DISCORD_BOT_TOKEN DEVIN_CREDENTIAL DISCORD_ALLOWED_USER_IDS REPO_URL DEVIN_MODEL DATA_DIR HOME; do [[ $2 == *"$v"* ]] || exit 1; done' _ "$RC" "$OUT"

# Invalid input.
new_env bad_url_http
run_ep REPO_URL=http://example.com/o/r.git
check "http:// REPO_URL rejected" test "$RC" -ne 0
new_env bad_url_creds
run_ep REPO_URL=https://user:pw@example.com/x
check "REPO_URL with credentials rejected" test "$RC" -ne 0
check "REPO_URL error does not echo password" bash -c '[[ $1 != *pw@* ]]' _ "$ERR"

new_env bad_cred
run_ep 'DEVIN_CREDENTIAL=bad"value$x'
check "bad credential charset rejected" test "$RC" -ne 0
check "bad credential not echoed" bash -c '[[ $1 != *bad\"value* ]]' _ "$ERR"

new_env bad_ids
run_ep DISCORD_ALLOWED_USER_IDS=1,abc
check "non-numeric user IDs rejected" test "$RC" -ne 0

new_env bad_gh
run_ep GITHUB_TOKEN=bad-token
check "bad GITHUB_TOKEN rejected" test "$RC" -ne 0

# Valid run, hash-gated credentials.
new_env valid
cred="$HOME/.local/share/devin/credentials.toml"
run_ep
check "valid run exits 0 and runs command" bash -c '[[ $1 -eq 0 && $2 == *STUB* ]]' _ "$RC" "$OUT"
check "credentials.toml mode 600" test "$(mode_of "$cred")" = 600
check "devin dir mode 700" test "$(mode_of "$HOME/.local/share/devin")" = 700
check "credentials.toml content" test "$(cat "$cred")" = 'windsurf_api_key = "fake_credential_value"'
check "bridge and outbox dirs created" test -d "$DATA_DIR/bridge" -a -d "$DATA_DIR/outbox"

echo 'windsurf_api_key = "refreshed_by_devin"' >"$cred"
run_ep
check "same secret keeps modified file" test "$(cat "$cred")" = 'windsurf_api_key = "refreshed_by_devin"'
run_ep DEVIN_CREDENTIAL=another_fake_value
check "changed secret rewrites file" test "$(cat "$cred")" = 'windsurf_api_key = "another_fake_value"'
check "rewritten file mode 600" test "$(mode_of "$cred")" = 600

# GitHub token.
new_env gh
run_ep GITHUB_TOKEN=fake_token_123
check "GITHUB_TOKEN run exits 0" test "$RC" -eq 0
check ".git-credentials mode 600" test "$(mode_of "$HOME/.git-credentials")" = 600
check ".git-credentials content" test "$(cat "$HOME/.git-credentials")" = 'https://x-access-token:fake_token_123@github.com'
check "output never contains secrets" bash -c '[[ $1$2 != *fake_token_123* && $1$2 != *fake_credential_value* ]]' _ "$OUT" "$ERR"

if ((failures > 0)); then
  echo "$failures check(s) failed"
  exit 1
fi
echo "all checks passed"
