import stat

import pytest

from bridge.config import Settings, State
from bridge.devin import Runner
from bridge.handler import Handler

FAKE_DEVIN = r"""#!/usr/bin/env bash
case "${1:-}" in
  version) echo "devin 9.9.9-fake"; exit 0 ;;
  doctor) echo "doctor: all fine"; exit 0 ;;
  models)
    cat <<'LIST'
SWE
  swe-2-1-high      SWE-2.1 High  [262K context]
    aliases: swe-high
  swe-2-1-lightning SWE-2.1 Lightning  [262K context, $2.00/$8.00 per 1M]

Claude
  claude-sonnet     Claude Sonnet  [200K context, $3.00/$15.00 per 1M]
LIST
    exit 0 ;;
  list)
    printf '['; i=0
    while read -r id; do
      i=$((i+1)); if [[ $i -gt 1 ]]; then printf ','; fi
      printf '{"id":"%s","last_activity_at":%d}' "$id" "$i"
    done < "${FAKE_DEVIN_SESSIONS:-/dev/null}"
    printf ']\n'; exit 0 ;;
  mcp)
    if [[ -n "${FAKE_DEVIN_LOG:-}" ]]; then
      for a in "$@"; do printf '%s\0' "$a"; done > "$FAKE_DEVIN_LOG"
    fi
    if [[ "${FAKE_MCP_EXIT:-0}" != 0 ]]; then
      echo "error: unexpected argument '$*' found" >&2
      exit "$FAKE_MCP_EXIT"
    fi
    printf '%s' "${FAKE_MCP_OUTPUT-ok}"
    exit 0 ;;
esac
if [[ -n "${FAKE_DEVIN_LOG:-}" ]]; then
  for a in "$@"; do printf '%s\0' "$a"; done > "$FAKE_DEVIN_LOG"
  pwd -P > "${FAKE_DEVIN_LOG}.cwd"
fi
resume=0
for a in "$@"; do if [[ "$a" == "-r" ]]; then resume=1; fi; done
if [[ $resume == 0 && -z "${FAKE_DEVIN_NO_SESSION:-}" && -n "${FAKE_DEVIN_SESSIONS:-}" ]]; then
  n=0; if [[ -f "$FAKE_DEVIN_SESSIONS" ]]; then n=$(wc -l < "$FAKE_DEVIN_SESSIONS"); fi
  echo "sess-$((n + 1))" >> "$FAKE_DEVIN_SESSIONS"
fi
if [[ -n "${FAKE_DEVIN_OUTBOX_FILE:-}" ]]; then
  printf '%s' "${FAKE_DEVIN_OUTBOX_CONTENT:-data}" > "${FAKE_DEVIN_OUTBOX_DIR}/${FAKE_DEVIN_OUTBOX_FILE}"
fi
if [[ -n "${FAKE_DEVIN_SLEEP:-}" ]]; then sleep "$FAKE_DEVIN_SLEEP"; fi
printf '%s' "${FAKE_DEVIN_OUTPUT-fake devin output}"
echo "fake stderr" >&2
exit "${FAKE_DEVIN_EXIT:-0}"
"""


@pytest.fixture
def fake_devin(tmp_path, monkeypatch):
    path = tmp_path / "devin"
    path.write_text(FAKE_DEVIN)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("FAKE_DEVIN_LOG", str(tmp_path / "argv.log"))
    monkeypatch.setenv("FAKE_DEVIN_SESSIONS", str(tmp_path / "sessions.txt"))
    monkeypatch.setenv("FAKE_DEVIN_OUTBOX_DIR", str(tmp_path / "data" / "outbox"))
    for name in ("FAKE_DEVIN_SLEEP", "FAKE_DEVIN_EXIT", "FAKE_DEVIN_OUTBOX_FILE", "FAKE_DEVIN_OUTBOX_CONTENT", "FAKE_DEVIN_OUTPUT", "FAKE_MCP_OUTPUT", "FAKE_MCP_EXIT", "FAKE_DEVIN_NO_SESSION"):
        monkeypatch.delenv(name, raising=False)
    return path


@pytest.fixture
def settings(tmp_path, fake_devin):
    (tmp_path / "workdir").mkdir()
    return Settings(
        platform="discord",
        messaging_token="not-a-real-token",
        allowed_user_ids=frozenset({1}),
        allowed_guild_ids=frozenset(),
        allowed_channel_ids=frozenset(),
        allowed_bot_ids=frozenset(),
        default_model="swe-2-1-high",
        workdir=tmp_path / "workdir",
        data_dir=tmp_path / "data",
        devin_bin=str(fake_devin),
        lock_file=str(tmp_path / "lock"),
    )


@pytest.fixture
def runner(settings):
    return Runner(settings)


@pytest.fixture
def make_handler(settings):
    """Build a Handler with freshly loaded State (as after a restart)."""

    def make(settings=settings):
        state = State.load(settings.state_file, settings.default_model)
        return Handler(settings, state, Runner(settings))

    return make


@pytest.fixture
def cwd_log(tmp_path):
    def read():
        p = tmp_path / "argv.log.cwd"
        return p.read_text().strip() if p.exists() else None
    return read


@pytest.fixture
def argv_log(tmp_path):
    def read():
        p = tmp_path / "argv.log"
        return p.read_text().split("\0")[:-1] if p.exists() else None

    return read
