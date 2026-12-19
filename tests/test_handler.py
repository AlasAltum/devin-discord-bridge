import asyncio
import logging
from dataclasses import replace

import pytest

from bridge.handler import Handler


class Replies:
    def __init__(self):
        self.items: list[tuple[str, list | None]] = []
        self.file_texts: dict[str, str] = {}

    async def __call__(self, text, files=None):
        self.items.append((text, files))
        # a file is deleted after the reply returns, so read it now
        for f in files or []:
            self.file_texts[f.name] = f.read_bytes().decode(errors="replace")

    @property
    def texts(self):
        return [t for t, _ in self.items]

    @property
    def joined(self):
        return "\n".join(self.texts)
    @property
    def all_text(self):
        return self.joined + "\n" + "\n".join(self.file_texts.values())


def send(handler, text, *, user=1, guild=None, channel=100, bot=False, name="alice", mentioned=True, parent=None):
    replies = Replies()
    asyncio.run(handler.handle(user, guild, channel, bot, name, text, replies, mentioned=mentioned, parent_id=parent))
    return replies


def test_unauthorized_user_gets_nothing_and_no_subprocess(make_handler, argv_log):
    h = make_handler()
    for text in ("do something", "!help", "!model", "!version", "!cancel"):
        assert send(h, text, user=2).items == []
    assert argv_log() is None


def test_bot_author_ignored(make_handler, argv_log):
    assert send(make_handler(), "hello", bot=True).items == []
    assert argv_log() is None


def test_allow_listed_bot_gets_through(settings, make_handler):
    h = make_handler(replace(settings, allowed_user_ids=frozenset({9}), allowed_bot_ids=frozenset({9})))
    assert send(h, "hello", user=9, bot=True).texts == ["fake devin output"]


def test_other_bot_still_ignored_when_one_is_allow_listed(settings, make_handler):
    h = make_handler(replace(settings, allowed_user_ids=frozenset({1, 8, 9}), allowed_bot_ids=frozenset({9})))
    assert send(h, "hello", user=8, bot=True).items == []


def test_blank_text_ignored(make_handler):
    assert send(make_handler(), "   \n").items == []


def test_guild_and_channel_filters(settings, make_handler):
    h = make_handler(replace(settings, allowed_guild_ids=frozenset({10}), allowed_channel_ids=frozenset({100})))
    assert send(h, "!help", guild=11, channel=100).items == []
    assert send(h, "!help", guild=10, channel=101).items == []
    assert send(h, "!help", guild=10, channel=100).items != []


def test_dm_skips_guild_and_channel_filters(settings, make_handler):
    h = make_handler(replace(settings, allowed_guild_ids=frozenset({10}), allowed_channel_ids=frozenset({100})))
    assert send(h, "!help", guild=None, channel=555).items != []


def test_help(make_handler):
    out = send(make_handler(), "!help").joined
    for name in ("!model", "!models", "!new", "!status", "!doctor", "!version", "!cancel"):
        assert name in out


def test_version_and_doctor(make_handler):
    h = make_handler()
    assert "devin 9.9.9-fake" in send(h, "!version").joined
    assert "doctor: all fine" in send(h, "!doctor").joined


def test_version_failure_reported(settings, make_handler):
    h = make_handler(replace(settings, devin_bin="/nonexistent/devin"))
    assert "cannot start" in send(h, "!version").joined


def test_models_list_and_filter(make_handler):
    h = make_handler()
    out = send(h, "!models").joined
    assert "`swe-2-1-high` SWE-2.1 High" in out and "PAID" in out
    filtered = send(h, "!models claude").joined
    assert "claude-sonnet" in filtered and "swe-2-1-high" not in filtered
    assert "No models match" in send(h, "!models zzz").joined
    high_line = [l for l in out.splitlines() if "swe-2-1-high" in l][0]
    assert "PAID" not in high_line


def test_model_show(make_handler):
    out = send(make_handler(), "!model").joined
    assert "swe-2-1-high" in out


def test_model_set_persists_across_new_handler(make_handler):
    h = make_handler()
    assert "set to `claude-sonnet`" in send(h, "!model claude-sonnet").joined
    fresh = make_handler()
    assert fresh.state.model == "claude-sonnet"
    assert "claude-sonnet" in send(fresh, "!model").joined


def test_model_paid_warning(make_handler):
    assert "PAID" in send(make_handler(), "!model swe-2-1-lightning").joined
    assert "PAID" not in send(make_handler(), "!model swe-2-1-high").joined


@pytest.mark.parametrize("slug", ["nope", "UPPER_!", "../x", "-flag"])
def test_model_unknown_or_invalid_rejected(make_handler, slug):
    h = make_handler()
    out = send(h, f"!model {slug}").joined
    assert "set to" not in out
    assert h.state.model == "swe-2-1-high"
    assert not h.settings.state_file.exists()


def test_model_list_failure_leaves_model_unchanged(settings, make_handler):
    h = make_handler(replace(settings, devin_bin="/nonexistent/devin"))
    out = send(h, "!model claude-sonnet").joined
    assert "model unchanged" in out and h.state.model == "swe-2-1-high"


def test_prompt_runs_devin_and_saves_the_channel_session(make_handler, argv_log):
    h = make_handler()
    out = send(h, "fix the bug", name="alice")
    assert out.texts == ["fake devin output"]
    argv = argv_log()
    assert "-r" not in argv and argv[1] == "swe-2-1-high"
    assert "fix the bug" in argv[argv.index("-p") + 1]
    assert h.state.sessions == {"100": "sess-1"}
    assert make_handler().state.sessions == {"100": "sess-1"}
    send(h, "again")
    argv = argv_log()
    assert argv[argv.index("-r") + 1] == "sess-1"


def test_new_resets_session(make_handler, argv_log):
    h = make_handler()
    send(h, "one")
    assert "fresh session" in send(h, "!new").joined
    assert make_handler().state.sessions == {}
    send(h, "two")
    assert "-r" not in argv_log()
    assert h.state.sessions == {"100": "sess-2"}


def test_failed_run_does_not_save_a_session(make_handler, monkeypatch):
    monkeypatch.setenv("FAKE_DEVIN_EXIT", "3")
    h = make_handler()
    out = send(h, "x")
    assert out.texts == ["Devin exited with code 3\nfake stderr"]
    assert h.state.sessions == {}


def test_failed_run_stderr_tail_limited(make_handler, monkeypatch, tmp_path):
    h = make_handler()
    from bridge.devin import RunResult

    async def fake_run(*a, **k):
        return RunResult(returncode=1, stderr="e" * 5000)

    h.runner.run = fake_run
    out = send(h, "x")
    assert len(out.texts) == 1 and len(out.texts[0]) <= 2000
    assert out.texts[0].startswith("Devin exited with code 1\n")


def test_empty_output(make_handler, monkeypatch):
    monkeypatch.setenv("FAKE_DEVIN_OUTPUT", "")
    assert send(make_handler(), "x").texts == ["(no output)"]


def test_long_output_is_split_and_the_rest_is_attached(make_handler, monkeypatch, settings):
    full = "\n".join(["line " + "z" * 90 + f" {i}" for i in range(500)])  # about 50000 characters
    monkeypatch.setenv("FAKE_DEVIN_OUTPUT", full)
    monkeypatch.setenv("FAKE_DEVIN_OUTBOX_FILE", "result.png")
    out = send(make_handler(), "x")
    pieces, note = out.items[:5], out.items[5]
    assert len(out.items) == 6  # five text pieces and the overflow note
    assert all(0 < len(text) <= 2000 for text, _ in pieces)
    assert all(files is None for _, files in pieces[1:])
    assert [p.name for p in pieces[0][1]] == ["result.png"]
    assert pieces[0][0].startswith("line zzz")
    assert all(text.endswith(tuple(f" {i}" for i in range(500))) for text, _ in pieces)  # split at newlines, not mid-line
    assert note[0] == "[... the answer continues in the attached answer.md]"
    assert [f.name for f in note[1]] == ["answer.md"]
    assert "line " + "z" * 90 + " 499" in out.file_texts["answer.md"]
    inline = "\n".join(text for text, _ in pieces) + "\n" + out.file_texts["answer.md"]
    for i in range(0, 500, 137):  # no line is lost between the pieces and the attachment
        assert "line " + "z" * 90 + f" {i}" in inline
    assert not (settings.data_dir / "replies").exists() or list((settings.data_dir / "replies").iterdir()) == []


def test_medium_output_is_split_without_a_file(make_handler, monkeypatch):
    text = "\n".join(["line " + "z" * 90 + f" {i}" for i in range(50)])  # about 5000 characters
    monkeypatch.setenv("FAKE_DEVIN_OUTPUT", text)
    out = send(make_handler(), "x")
    assert 2 <= len(out.items) <= 3
    assert all(len(t) <= 2000 for t in out.texts)
    assert all(files is None for _, files in out.items)
    assert "\n".join(out.texts).count("line ") == 50


def test_output_of_exactly_five_pieces_has_no_attachment(make_handler, monkeypatch):
    monkeypatch.setenv("FAKE_DEVIN_OUTPUT", "x" * 2000 * 5)
    out = send(make_handler(), "x")
    assert out.texts == ["x" * 2000] * 5
    assert all(files is None for _, files in out.items)
def test_text_up_to_2000_characters_stays_inline(make_handler, monkeypatch):
    monkeypatch.setenv("FAKE_DEVIN_OUTPUT", "a" * 2000)
    out = send(make_handler(), "x")
    assert out.items == [("a" * 2000, None)]
def test_more_than_ten_files_go_in_follow_up_messages(make_handler, settings):
    h = make_handler()
    files = []
    for i in range(12):
        p = settings.data_dir / f"f{i}.txt"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
        files.append(p)
    replies = Replies()
    asyncio.run(h._send(replies, "short", files))
    assert [len(f or []) for _, f in replies.items] == [10, 2]
    assert replies.texts == ["short", "(more files)"]

def test_devin_output_masks_exact_container_secrets(make_handler, monkeypatch):
    monkeypatch.setenv("DEVIN_CREDENTIAL", "devin-test-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "github-test-secret")
    monkeypatch.setenv("FAKE_DEVIN_OUTPUT", "discord not-a-real-token devin devin-test-secret github github-test-secret")
    out = send(make_handler(), "x")
    assert out.texts == ["discord *** devin *** github ***"]
    assert "not-a-real-token" not in out.all_text
    assert "devin-test-secret" not in out.all_text
    assert "github-test-secret" not in out.all_text


def test_devin_error_output_masks_exact_container_secrets(make_handler, monkeypatch):
    monkeypatch.setenv("DEVIN_CREDENTIAL", "devin-test-secret")
    monkeypatch.setenv("FAKE_DEVIN_EXIT", "3")
    # The fake writes only "fake stderr" to stderr; patch the runner for a secret-bearing failure.
    from bridge.devin import RunResult

    async def fake_run(*a, **k):
        return RunResult(returncode=1, stderr="failed with devin-test-secret")

    h = make_handler()
    h.runner.run = fake_run
    out = send(h, "x")
    assert "devin-test-secret" not in out.all_text
    assert "failed with ***" in out.all_text


def test_outbox_file_masks_exact_container_secrets(make_handler, monkeypatch):
    monkeypatch.setenv("DEVIN_CREDENTIAL", "devin-test-secret")
    monkeypatch.setenv("FAKE_DEVIN_OUTBOX_FILE", "secret.txt")
    monkeypatch.setenv("FAKE_DEVIN_OUTBOX_TEXT", "token=devin-test-secret")
    out = send(make_handler(), "x")
    assert out.file_texts["secret.txt"] == "token=***"
    assert "devin-test-secret" not in out.all_text



def test_output_masks_secrets_stored_in_the_mcp_config(make_handler, monkeypatch, tmp_path):
    home = tmp_path / "home"
    config = home / ".config" / "devin" / "mcp_config.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"mcpServers":{"docs":{"env":{"API_KEY":"mcp-env-secret"},"headers":{"Authorization":"Bearer mcp-header-secret"},"url":"https://user:passsecret@example.com/mcp?key=url-secret"}}}')
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FAKE_DEVIN_OUTPUT", "mcp-env-secret mcp-header-secret key=url-secret url-secret passsecret")
    out = send(make_handler(), "x")
    assert out.texts == ["*** *** *** *** ***"]

def test_mcp_output_masks_exact_container_secrets(make_handler, monkeypatch):
    monkeypatch.setenv("DEVIN_CREDENTIAL", "devin-test-secret")
    monkeypatch.setenv("FAKE_MCP_OUTPUT", "configured with devin-test-secret")
    out = send(make_handler(), "!mcp list")
    assert "devin-test-secret" not in out.all_text
    assert "configured with ***" in out.all_text

def test_busy_reply_and_new_refused_while_busy(make_handler, monkeypatch):
    monkeypatch.setenv("FAKE_DEVIN_SLEEP", "1")
    h = make_handler()

    async def scenario():
        first, second, new, status = Replies(), Replies(), Replies(), Replies()
        t = asyncio.create_task(h.handle(1, None, 1, False, "alice", "slow task", first))
        await asyncio.sleep(0.4)
        await h.handle(1, None, 1, False, "bob", "another", second)
        await h.handle(1, None, 1, False, "bob", "!new", new)
        await h.handle(1, None, 1, False, "bob", "!status", status)
        await t
        return first, second, new, status

    first, second, new, status = asyncio.run(scenario())
    assert second.texts[0].startswith("BUSY:")
    assert new.texts[0].startswith("BUSY:")
    assert "Busy: yes" in status.joined and "alice" in status.joined
    assert first.texts == ["fake devin output"]
    assert h.state.sessions == {"1": "sess-1"}  # `!new` did not reset it


def test_status_idle(make_handler, settings):
    out = send(make_handler(), "!status").joined
    assert "Busy: no" in out and "swe-2-1-high" in out
    assert "none yet" in out and str(settings.workdir) in out


def test_cancel_running_task(make_handler, monkeypatch):
    monkeypatch.setenv("FAKE_DEVIN_SLEEP", "30")
    h = make_handler()

    async def scenario():
        first, cancel = Replies(), Replies()
        t = asyncio.create_task(h.handle(1, None, 1, False, "alice", "slow", first))
        await asyncio.sleep(0.4)
        await h.handle(1, None, 1, False, "alice", "!cancel", cancel)
        await asyncio.wait_for(t, 10)
        return first, cancel

    first, cancel = asyncio.run(scenario())
    assert first.texts == ["Cancelled."] and cancel.items == []
    assert h.state.sessions == {}


def test_cancel_when_idle(make_handler):
    assert "Nothing is running" in send(make_handler(), "!cancel").joined


def test_unknown_bang_command_is_a_prompt(make_handler, argv_log):
    send(make_handler(), "!foo bar")
    argv = argv_log()
    assert "!foo bar" in argv[argv.index("-p") + 1]


def test_prompt_text_not_logged(make_handler, caplog):
    import logging

    with caplog.at_level(logging.DEBUG):
        send(make_handler(), "TOP-SECRET-PROMPT-TEXT")
    assert "TOP-SECRET-PROMPT-TEXT" not in caplog.text
    assert "22 chars" in caplog.text


def test_shell_runs_command(make_handler):
    assert send(make_handler(), "!shell echo hi").texts == ["hi"]


def test_shell_disabled(settings, make_handler, tmp_path, argv_log):
    h = make_handler(replace(settings, enable_shell_command=False))
    marker = tmp_path / "created"
    out = send(h, f"!shell touch {marker}")
    assert "disabled" in out.joined and "ENABLE_SHELL_COMMAND=false" in out.joined
    assert not marker.exists() and argv_log() is None  # not run, not sent to Devin
    assert "!shell" not in send(h, "!help").joined
    assert "!shell" in send(make_handler(), "!help").joined


def test_shell_unauthorized_gets_nothing(make_handler, tmp_path):
    marker = tmp_path / "created"
    assert send(make_handler(), f"!shell touch {marker}", user=2).items == []
    assert not marker.exists()


def test_shell_usage(make_handler):
    assert send(make_handler(), "!shell").texts == ["Usage: !shell <command>"]
    assert send(make_handler(), "!shell   ").texts == ["Usage: !shell <command>"]


def test_shell_quotes_pipes_and_spacing_survive(make_handler):
    assert send(make_handler(), "!shell printf '%s' \"a  b\" | wc -c").texts == ["4"]


def test_shell_exit_code_marker(make_handler):
    out = send(make_handler(), "!shell echo boom; exit 3")
    assert out.texts == ["boom", "[exit code 3]"]


def test_shell_no_output(make_handler):
    assert send(make_handler(), "!shell true").texts == ["(no output)"]


def test_shell_output_truncated_marker(settings, make_handler):
    h = make_handler(replace(settings, shell_max_output=100))
    out = send(h, "!shell head -c 10000 /dev/zero | tr '\\0' x")
    assert out.texts == ["x" * 100, "[output truncated at 100 bytes]"]


def test_shell_timeout_marker(settings, make_handler):
    h = make_handler(replace(settings, shell_timeout=1))
    out = send(h, "!shell echo start; sleep 30")
    assert out.texts == ["start", "[timed out after 1s]"]


def test_cancel_running_shell(make_handler):
    h = make_handler()

    async def scenario():
        run, cancel = Replies(), Replies()
        t = asyncio.create_task(h.handle(1, None, 1, False, "alice", "!shell sleep 30", run))
        await asyncio.sleep(0.4)
        await h.handle(1, None, 1, False, "alice", "!cancel", cancel)
        await asyncio.wait_for(t, 10)
        return run, cancel

    run, cancel = asyncio.run(scenario())
    assert run.texts[-1] == "Cancelled." and cancel.items == []


def test_shell_not_busy_while_devin_runs(make_handler, monkeypatch):
    monkeypatch.setenv("FAKE_DEVIN_SLEEP", "1")
    h = make_handler()

    async def scenario():
        task_replies, shell_replies = Replies(), Replies()
        t = asyncio.create_task(h.handle(1, None, 1, False, "alice", "slow task", task_replies))
        await asyncio.sleep(0.4)
        await h.handle(1, None, 1, False, "alice", "!shell echo hi", shell_replies)
        await t
        return task_replies, shell_replies

    task_replies, shell_replies = asyncio.run(scenario())
    assert shell_replies.texts == ["hi"] and task_replies.texts == ["fake devin output"]


def test_two_concurrent_shell_commands_second_is_busy(make_handler):
    h = make_handler()

    async def scenario():
        first, second = Replies(), Replies()
        t = asyncio.create_task(h.handle(1, None, 1, False, "alice", "!shell sleep 0.6; echo one", first))
        await asyncio.sleep(0.2)
        await h.handle(1, None, 1, False, "alice", "!shell echo two", second)
        await t
        return first, second

    first, second = asyncio.run(scenario())
    assert second.texts[0].startswith("BUSY:") and first.texts == ["one"]


def test_shell_command_text_not_logged(make_handler, caplog):
    import logging
    with caplog.at_level(logging.DEBUG):
        send(make_handler(), "!shell echo TOP-SECRET-COMMAND-TEXT > /dev/null")
    assert "TOP-SECRET-COMMAND-TEXT" not in caplog.text


MCP_CASES = [
    ("!mcp list", ["mcp", "list"]),
    ("!mcp get fetch", ["mcp", "get", "fetch"]),
    ("!mcp add-http docs https://example.com/mcp", ["mcp", "add", "-s", "user", "--transport", "http", "docs", "https://example.com/mcp"]),
    ("!mcp add-stdio fetch -- uvx mcp-server-fetch", ["mcp", "add", "-s", "user", "fetch", "--", "uvx", "mcp-server-fetch"]),
    ("!mcp remove fetch", ["mcp", "remove", "-s", "user", "fetch"]),
    ("!mcp enable fetch", ["mcp", "enable", "-s", "user", "fetch"]),
    ("!mcp disable fetch", ["mcp", "disable", "-s", "user", "fetch"]),
]


@pytest.mark.parametrize("text, argv", MCP_CASES)
def test_mcp_commands_call_devin_with_exact_argv(make_handler, argv_log, monkeypatch, text, argv):
    monkeypatch.setenv("FAKE_MCP_OUTPUT", "mcp says hi")
    assert send(make_handler(), text).texts == ["mcp says hi"]
    assert argv_log() == argv


def test_mcp_empty_output(make_handler, monkeypatch):
    monkeypatch.setenv("FAKE_MCP_OUTPUT", "")
    assert send(make_handler(), "!mcp list").texts == ["(no output)"]


def test_mcp_alone_and_unknown_give_usage(make_handler, argv_log):
    h = make_handler()
    for text in ("!mcp", "!mcp bogus"):
        out = send(h, text).joined
        assert "!mcp list" in out and "/mcp-add" in out
    assert argv_log() is None


def test_mcp_env_and_header_flags_rejected_without_subprocess(make_handler, argv_log):
    h = make_handler()
    for text in ("!mcp add-stdio x -e K=V -- cmd", "!mcp add-stdio x -H 'A: b' -- cmd", "!mcp add-http x https://a.example/m -e K=V"):
        assert "!mcp list" in send(h, text).joined
    assert argv_log() is None


def test_mcp_unauthorized_user_gets_nothing(make_handler, argv_log):
    assert send(make_handler(), "!mcp list", user=2).items == []
    assert argv_log() is None


def test_mcp_failure_reported(make_handler, monkeypatch):
    monkeypatch.setenv("FAKE_MCP_EXIT", "1")
    assert "exited with code 1" in send(make_handler(), "!mcp remove nope").joined


def test_mcp_runs_in_workdir(settings, make_handler, tmp_path):
    script = tmp_path / "pwd-devin"
    script.write_text('#!/usr/bin/env bash\npwd\n')
    script.chmod(0o755)
    h = make_handler(replace(settings, devin_bin=str(script)))
    out = send(h, "!mcp list").joined
    assert out == str(settings.workdir.resolve())


def test_help_lists_mcp(make_handler):
    out = send(make_handler(), "!help").joined
    assert "!mcp" in out and "/mcp-add" in out


ENV_SECRET = "ENVSECRET123"
HEADER_SECRET = "HDRSECRET456"
QUERY_SECRET = "QRYSECRET789"


def add_form(handler, *, user=1, guild=None, channel=100, name="srv", target="npx -y @scope/pkg",
             env=f"API_KEY={ENV_SECRET}", headers=f"Authorization: Bearer {HEADER_SECRET}"):
    replies = Replies()
    asyncio.run(handler.mcp_add_form(user, guild, channel, name, target, env, headers, replies))
    return replies


def test_mcp_add_form_success(make_handler, argv_log, caplog):
    caplog.set_level(logging.DEBUG)
    out = add_form(make_handler()).joined
    assert "Added MCP server srv (user scope)" in out
    assert "Env: API_KEY" in out and "Headers: Authorization" in out and "next task" in out
    assert ENV_SECRET not in out and HEADER_SECRET not in out
    assert argv_log() == [
        "mcp", "add", "-s", "user", "srv",
        f"--env=API_KEY={ENV_SECRET}", f"--header=Authorization: Bearer {HEADER_SECRET}",
        "--", "npx", "-y", "@scope/pkg",
    ]
    assert ENV_SECRET not in caplog.text and HEADER_SECRET not in caplog.text
    assert "mcp-add of server srv from user 1" in caplog.text


def test_mcp_add_form_not_allowed(make_handler, argv_log):
    out = add_form(make_handler(), user=2)
    assert out.texts == ["You are not allowed to use this bot."]
    assert argv_log() is None


def test_mcp_add_form_guild_and_channel_filters(settings, make_handler, argv_log):
    h = make_handler(replace(settings, allowed_guild_ids=frozenset({10}), allowed_channel_ids=frozenset({100})))
    assert add_form(h, guild=11, channel=100).texts == ["You are not allowed to use this bot."]
    assert add_form(h, guild=10, channel=101).texts == ["You are not allowed to use this bot."]
    assert argv_log() is None
    assert "Added MCP server" in add_form(h, guild=10, channel=100).joined
    assert "Added MCP server" in add_form(h, guild=None, channel=555).joined


def test_mcp_add_form_cli_failure_is_scrubbed(make_handler, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("FAKE_MCP_EXIT", "2")
    target = f"https://user:pw@example.com/mcp?token={QUERY_SECRET}"
    out = add_form(make_handler(), target=target).joined
    assert "Could not add MCP server srv" in out and "***" in out
    for secret in (ENV_SECRET, HEADER_SECRET, QUERY_SECRET, "user:pw"):
        assert secret not in out and secret not in caplog.text
    assert "example.com" not in caplog.text


def test_mcp_add_form_stdio_failure_is_scrubbed(make_handler, monkeypatch):
    monkeypatch.setenv("FAKE_MCP_EXIT", "2")
    out = add_form(make_handler()).joined
    assert "***" in out and ENV_SECRET not in out and HEADER_SECRET not in out


def test_mcp_add_form_validation_errors_contain_no_secret(make_handler, argv_log, caplog):
    caplog.set_level(logging.DEBUG)
    h = make_handler()
    bad = [
        add_form(h, env=f"BAD KEY={ENV_SECRET}"),
        add_form(h, headers=f"Bad Name: {HEADER_SECRET}"),
        add_form(h, name="-x"),
        add_form(h, target=f"cmd '{ENV_SECRET}"),
    ]
    for out in bad:
        assert len(out.texts) == 1
        assert ENV_SECRET not in out.joined and HEADER_SECRET not in out.joined
    assert ENV_SECRET not in caplog.text and HEADER_SECRET not in caplog.text
    assert argv_log() is None

def test_shell_env_dump_warns_and_masks_secrets(settings, make_handler, monkeypatch):
    monkeypatch.setenv("DEVIN_CREDENTIAL", "devin-secret-value-123")
    monkeypatch.setenv("GITHUB_TOKEN", "gh-secret-value-456")
    out = send(make_handler(), "!shell env")
    assert "not recommended" in out.texts[0]
    body = out.all_text  # the environment may be long enough to be attached as a file
    assert "devin-secret-value-123" not in body and "gh-secret-value-456" not in body
    assert "DEVIN_CREDENTIAL=***" in body
def test_shell_discord_token_is_masked(settings, make_handler):
    out = send(make_handler(), f"!shell echo {settings.discord_token}")
    assert settings.discord_token not in out.joined and "***" in out.joined
def test_shell_normal_command_has_no_warning(make_handler):
    assert send(make_handler(), "!shell echo environment").texts == ["environment"]
