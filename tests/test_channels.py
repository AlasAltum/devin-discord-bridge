from dataclasses import replace
from tests.test_handler import send

G = 7  # a guild (server) id; guild=None means a direct message


def ask(h, text, channel, **kw):
    return send(h, text, guild=G, channel=channel, **kw)


def test_server_message_without_mention_is_ignored(make_handler, argv_log):
    h = make_handler()
    ask(h, "!enable", 100)
    assert ask(h, "hello there", 100, mentioned=False).items == []
    assert argv_log() is None


def test_unenabled_channel_gets_a_hint_and_no_run(make_handler, argv_log):
    r = ask(make_handler(), "fix the bug", 100)
    assert "not enabled" in r.joined and "!enable" in r.joined
    assert argv_log() is None


def test_enable_then_prompt_runs_and_enable_is_saved(make_handler, argv_log):
    h = make_handler()
    assert "listens in this channel" in ask(h, "!enable", 100).joined
    assert make_handler().state.enabled_channels == {"100"}
    assert ask(h, "fix the bug", 100).texts == ["fake devin output"]
    assert argv_log() is not None


def test_unlisted_user_cannot_enable_a_channel(make_handler):
    h = make_handler()
    assert ask(h, "!enable", 100, user=2).items == []
    assert h.state.enabled_channels == set()


def test_channel_allow_list_blocks_enabling(settings, make_handler):
    h = make_handler(replace(settings, allowed_guild_ids=frozenset({G}), allowed_channel_ids=frozenset({100})))
    assert ask(h, "!enable", 200).items == []
    assert h.state.enabled_channels == set()
    assert "listens" in ask(h, "!enable", 100).joined


def test_each_channel_has_its_own_session(make_handler, argv_log):
    h = make_handler()
    for ch in (100, 200):
        ask(h, "!enable", ch)
    ask(h, "task a", 100)
    ask(h, "task b", 200)
    assert h.state.sessions == {"100": "sess-1", "200": "sess-2"}
    ask(h, "more a", 100)
    argv = argv_log()
    assert argv[argv.index("-r") + 1] == "sess-1"
    ask(h, "more b", 200)
    argv = argv_log()
    assert argv[argv.index("-r") + 1] == "sess-2"


def test_new_only_resets_its_own_channel(make_handler):
    h = make_handler()
    for ch in (100, 200):
        ask(h, "!enable", ch)
        ask(h, "task", ch)
    ask(h, "!new", 100)
    assert h.state.sessions == {"200": "sess-2"}


def test_disable_stops_listening_and_forgets_the_session(make_handler, argv_log):
    h = make_handler()
    ask(h, "!enable", 100)
    ask(h, "task", 100)
    assert "no longer listens" in ask(h, "!disable", 100).joined
    assert h.state.enabled_channels == set() and h.state.sessions == {}
    assert "not enabled" in ask(h, "task again", 100).joined


def test_thread_of_an_enabled_channel_listens_with_its_own_session(make_handler, argv_log):
    h = make_handler()
    ask(h, "!enable", 100)
    assert ask(h, "in a thread", 300, parent=100).texts == ["fake devin output"]
    assert h.state.sessions == {"300": "sess-1"}
    assert "not enabled" in ask(h, "elsewhere", 301, parent=999).joined


def test_thread_inherits_the_channel_allow_list(settings, make_handler):
    h = make_handler(replace(settings, allowed_guild_ids=frozenset({G}), allowed_channel_ids=frozenset({100})))
    ask(h, "!enable", 100)
    assert ask(h, "in a thread", 300, parent=100).texts == ["fake devin output"]


def test_direct_messages_need_no_mention_and_no_enable(make_handler):
    r = send(make_handler(), "hi", guild=None, channel=55, mentioned=False)
    assert r.texts == ["fake devin output"]


def test_channels_command_lists_enabled_channels(make_handler):
    h = make_handler()
    assert "none" in send(h, "!channels").joined
    ask(h, "!enable", 100)
    ask(h, "!enable", 200)
    assert send(h, "!channels").joined == "Enabled channels: <#100>, <#200>"


def test_channels_command_uses_the_real_channel_of_a_slack_thread(make_handler):
    h = make_handler()
    h.state.enabled_channels.add("C123:1700.1")
    assert send(h, "!channels").joined == "Enabled channels: <#C123>"


def test_status_shows_the_channel_session(make_handler):
    h = make_handler()
    ask(h, "!enable", 100)
    assert "none yet" in ask(h, "!status", 100).joined
    ask(h, "task", 100)
    assert "sess-1" in ask(h, "!status", 100).joined


def test_old_state_file_without_channels_still_loads(settings, make_handler):
    settings.state_file.parent.mkdir(parents=True, exist_ok=True)
    settings.state_file.write_text('{"model": "swe-2-1-high", "continue_session": true}')
    h = make_handler()
    assert h.state.enabled_channels == set() and h.state.sessions == {}
