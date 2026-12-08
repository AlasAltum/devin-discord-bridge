#!/usr/bin/env bash
# Validates the environment, renders the Devin credentials file, configures git,
# exports GH_TOKEN (from GITHUB_TOKEN, for gh), clones the target repo, then execs
# the given command (the bridge by default).
# Never prints secret values.
set -euo pipefail

fail() {
  echo "ERROR: $*" >&2
  exit 1
}

platform="${BRIDGE_PLATFORM:-}"
if [[ -z "$platform" ]]; then
  if [[ -n "${SLACK_BOT_TOKEN:-}" || -n "${SLACK_APP_TOKEN:-}" ]]; then platform=slack; else platform=discord; fi
fi
[[ "$platform" == discord || "$platform" == slack ]] || fail "BRIDGE_PLATFORM must be discord or slack"

missing=()
if [[ "$platform" == slack ]]; then
  required=(SLACK_BOT_TOKEN SLACK_APP_TOKEN DEVIN_CREDENTIAL SLACK_ALLOWED_USER_IDS REPO_URL DEVIN_MODEL DATA_DIR HOME)
else
  required=(DISCORD_BOT_TOKEN DEVIN_CREDENTIAL DISCORD_ALLOWED_USER_IDS REPO_URL DEVIN_MODEL DATA_DIR HOME)
fi
for name in "${required[@]}"; do
  if [[ -z "${!name:-}" ]]; then
    missing+=("$name")
  fi
done
if ((${#missing[@]} > 0)); then
  list=$(printf '%s, ' "${missing[@]}")
  fail "missing required env var(s): ${list%, }"
fi

if [[ "$platform" == slack ]]; then
  [[ "$SLACK_ALLOWED_USER_IDS" =~ ^[A-Za-z0-9_-]+(,[A-Za-z0-9_-]+)*$ ]] \
    || fail "SLACK_ALLOWED_USER_IDS must be comma-separated Slack user IDs"
else
  [[ "$DISCORD_ALLOWED_USER_IDS" =~ ^[0-9]+(,[0-9]+)*$ ]] \
    || fail "DISCORD_ALLOWED_USER_IDS must be comma-separated numeric user IDs"
fi
[[ "$REPO_URL" == https://* ]] || fail "REPO_URL must start with https://"
[[ "$REPO_URL" != *@* ]] || fail "REPO_URL must not contain embedded credentials (user@)"
cred_re='^[A-Za-z0-9._~+/=$-]+$' # single quotes: $- would expand in the shell
[[ "$DEVIN_CREDENTIAL" =~ $cred_re ]] \
  || fail "DEVIN_CREDENTIAL contains characters outside [A-Za-z0-9._~+/=$-]"
if [[ -n "${GITHUB_TOKEN:-}" ]]; then
  [[ "$GITHUB_TOKEN" =~ ^[A-Za-z0-9_]+$ ]] || fail "GITHUB_TOKEN contains characters outside [A-Za-z0-9_]"
fi

# Devin credentials: re-render only when the secret changed, so a token that
# Devin refreshed on disk is not overwritten by the stale secret on restart.
devin_dir="$HOME/.local/share/devin"
mkdir -p -m 700 "$devin_dir"
cred_file="$devin_dir/credentials.toml"
hash_file="$devin_dir/.credential.sha256"
new_hash=$(printf '%s' "$DEVIN_CREDENTIAL" | sha256sum | cut -d' ' -f1)
old_hash=$(cat "$hash_file" 2>/dev/null || true)
if [[ "$new_hash" != "$old_hash" || ! -f "$cred_file" ]]; then
  (
    umask 077
    printf 'windsurf_api_key = "%s"\n' "$DEVIN_CREDENTIAL" >"$cred_file"
    printf '%s\n' "$new_hash" >"$hash_file"
  )
fi

# Global Devin rules (AGENTS.md in the user config directory): how to send files back to the user.
# Written at every start; the user's own rules go in AGENTS.local.md next to it.
rules_template="${DEVIN_RULES_TEMPLATE:-/usr/local/share/devin-bridge/AGENTS.md}"
[[ -f "$rules_template" ]] || fail "Devin rules template $rules_template is missing"
mkdir -p "$HOME/.config/devin"
sed "s|{{DATA_DIR}}|$DATA_DIR|g" "$rules_template" >"$HOME/.config/devin/AGENTS.md"
git config --global user.name 'Devin Bridge'
git config --global user.email 'devin-bridge@users.noreply.github.com'
if [[ -n "${GITHUB_TOKEN:-}" ]]; then
  (
    umask 077
    printf 'https://x-access-token:%s@github.com\n' "$GITHUB_TOKEN" >"$HOME/.git-credentials"
  )
  git config --global credential.helper store
  export GH_TOKEN="$GITHUB_TOKEN"
fi

workdir="$DATA_DIR/workspace/repo"
if [[ ! -d "$workdir/.git" ]]; then
  mkdir -p "$(dirname "$workdir")"
  git clone --quiet -- "$REPO_URL" "$workdir" >/dev/null \
    || fail "git clone of REPO_URL failed (check the URL and, for private repos, GITHUB_TOKEN)"
fi

rm -rf "$DATA_DIR/inbox" # leftovers of a crashed run
mkdir -p "$DATA_DIR/bridge" "$DATA_DIR/outbox"
export DEVIN_WORKDIR="$workdir"

exec "$@"
