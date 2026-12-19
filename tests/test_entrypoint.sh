#!/usr/bin/env bash
# Tests docker/entrypoint.sh with a stub `python` and a pre-made .git directory.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENTRYPOINT="$ROOT/docker/entrypoint.sh"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

mkdir -p "$TMP/bin"
printf '#!/bin/sh\necho STUB\n' >"$TMP/bin/python"
printf '#!/bin/sh\nif [ "${GH_TOKEN:-}" = fake_token_123 ]; then echo GH_OK; else echo NO_GH; fi\n' >"$TMP/bin/ghcheck"
chmod +x "$TMP/bin/python" "$TMP/bin/ghcheck"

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
# EP_CMD is the command the entrypoint execs (default python).
run_ep() {
  OUT="" ERR="" RC=0
  OUT=$(env -i PATH="$TMP/bin:$PATH" DATA_DIR="$DATA_DIR" HOME="$HOME" \
    GIT_CONFIG_GLOBAL="$HOME/.gitconfig" \
    DISCORD_BOT_TOKEN=fake_discord DEVIN_CREDENTIAL=fake_credential_value \
    DEVIN_RULES_TEMPLATE="${RULES_TEMPLATE:-$ROOT/docker/devin-agents.md}" \
    ALLOWED_USER_IDS=1,2 REPO_URL=https://example.com/o/r.git \
    DEVIN_MODEL=swe-2-1-high "$@" "$ENTRYPOINT" "${EP_CMD:-python}" 2>"$TMP/err") || RC=$?
  ERR=$(cat "$TMP/err")
}

mode_of() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }

# Missing variables: each one is named.
for var in DISCORD_BOT_TOKEN DEVIN_CREDENTIAL ALLOWED_USER_IDS REPO_URL DEVIN_MODEL; do
  new_env "missing_$var"
  run_ep "$var="
  check "missing $var rejected and named" bash -c '[[ $1 -ne 0 && $2 == *"ERROR: missing required env var(s):"*"$3"* ]]' _ "$RC" "$ERR" "$var"
done
new_env missing_all
OUT=$(env -i PATH="$TMP/bin:$PATH" "$ENTRYPOINT" python 2>&1) && RC=0 || RC=$?
check "no env: exit 1 naming every var" bash -c '[[ $1 -eq 1 ]]; for v in DISCORD_BOT_TOKEN DEVIN_CREDENTIAL ALLOWED_USER_IDS REPO_URL DEVIN_MODEL DATA_DIR HOME; do [[ $2 == *"$v"* ]] || exit 1; done' _ "$RC" "$OUT"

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

new_env dollar_cred
run_ep 'DEVIN_CREDENTIAL=prefix-token$eyJhbGci.payload_x.sig-y'
check "credential with \$ accepted" test "$RC" -eq 0
check "credential with \$ written verbatim" test "$(cat "$HOME/.local/share/devin/credentials.toml")" = 'windsurf_api_key = "prefix-token$eyJhbGci.payload_x.sig-y"'
new_env rules
run_ep
rules="$HOME/.config/devin/AGENTS.md"
check "global Devin rules written" test -f "$rules"
check "rules name the outbox of this DATA_DIR" grep -qF "$DATA_DIR/outbox" "$rules"
check "rules placeholder replaced" bash -c '! grep -q "{{" "$1"' _ "$rules"
echo "my own edit" >"$rules"
run_ep
check "rules rewritten at every start" bash -c '! grep -q "my own edit" "$1"' _ "$rules"
new_env no_rules_template
RULES_TEMPLATE=/nonexistent/AGENTS.md run_ep
check "missing rules template fails fast" test "$RC" -ne 0
check "missing rules template is named" bash -c '[[ $1 == *"rules template"* ]]' _ "$ERR"
new_env stale_inbox
mkdir -p "$DATA_DIR/inbox/leftover" && touch "$DATA_DIR/inbox/leftover/image-1.png"
run_ep
check "stale inbox removed at start" test ! -e "$DATA_DIR/inbox/leftover"
new_env bad_ids
run_ep ALLOWED_USER_IDS=1,abc
check "non-numeric Discord user IDs rejected" test "$RC" -ne 0

new_env legacy_ids
run_ep ALLOWED_USER_IDS= DISCORD_ALLOWED_USER_IDS=1,2
check "legacy DISCORD_ALLOWED_USER_IDS still accepted" test "$RC" -eq 0

new_env bad_platform
run_ep BRIDGE_PLATFORM=teams
check "unknown BRIDGE_PLATFORM rejected" test "$RC" -ne 0

new_env slack_valid
run_ep BRIDGE_PLATFORM=slack DISCORD_BOT_TOKEN= SLACK_BOT_TOKEN=xoxb-fake SLACK_APP_TOKEN=xapp-fake ALLOWED_USER_IDS=U1,U2
check "valid Slack environment accepted without Discord token" test "$RC" -eq 0

for var in SLACK_BOT_TOKEN SLACK_APP_TOKEN; do
  new_env "slack_missing_$var"
  run_ep BRIDGE_PLATFORM=slack DISCORD_BOT_TOKEN= SLACK_BOT_TOKEN=xoxb-fake SLACK_APP_TOKEN=xapp-fake ALLOWED_USER_IDS=U1,U2 "$var="
  check "missing $var rejected and named" bash -c '[[ $1 -ne 0 && $2 == *"$3"* ]]' _ "$RC" "$ERR" "$var"
done

new_env slack_bad_bot_token
run_ep BRIDGE_PLATFORM=slack DISCORD_BOT_TOKEN= SLACK_BOT_TOKEN=not-xoxb SLACK_APP_TOKEN=xapp-fake ALLOWED_USER_IDS=U1
check "bad Slack bot token prefix rejected" test "$RC" -ne 0

new_env slack_bad_app_token
run_ep BRIDGE_PLATFORM=slack DISCORD_BOT_TOKEN= SLACK_BOT_TOKEN=xoxb-fake SLACK_APP_TOKEN=not-xapp ALLOWED_USER_IDS=U1
check "bad Slack app token prefix rejected" test "$RC" -ne 0

new_env slack_bad_ids
run_ep BRIDGE_PLATFORM=slack DISCORD_BOT_TOKEN= SLACK_BOT_TOKEN=xoxb-fake SLACK_APP_TOKEN=xapp-fake ALLOWED_USER_IDS=1,2
check "numeric user IDs rejected for Slack" test "$RC" -ne 0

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

EP_CMD=ghcheck run_ep GITHUB_TOKEN=fake_token_123
check "GITHUB_TOKEN exported as GH_TOKEN to the command" bash -c '[[ $1 == *GH_OK* && $1 != *fake_token_123* && $2 != *fake_token_123* ]]' _ "$OUT" "$ERR"
new_env no_gh
EP_CMD=ghcheck run_ep
check "no GITHUB_TOKEN: GH_TOKEN not set" bash -c '[[ $1 == *NO_GH* ]]' _ "$OUT"
if ((failures > 0)); then
  echo "$failures check(s) failed"
  exit 1
fi
echo "all checks passed"
