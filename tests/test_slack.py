import asyncio
import json
from dataclasses import replace
from pathlib import Path

from bridge import slack_adapter as slack


BOT = "UBOT"


class FakeWeb:
    def __init__(self):
        self.messages = []
        self.uploads = []
        self.ephemeral = []
        self.modals = []
        self.users = {}

    async def chat_postMessage(self, **kwargs):
        self.messages.append(kwargs)

    async def files_upload_v2(self, **kwargs):
        path = Path(kwargs["file"])
        self.uploads.append({**kwargs, "content": path.read_bytes()})

    async def chat_postEphemeral(self, **kwargs):
        self.ephemeral.append(kwargs)

    async def views_open(self, **kwargs):
        self.modals.append(kwargs)

    async def users_info(self, user):
        return {"user": {"id": user, "real_name": "Alice Example", "profile": {"display_name": "alice"}}}


def run(coro):
    return asyncio.run(coro)


def test_strip_slack_mention():
    assert slack.strip_mention("<@UBOT> !status", BOT) == "!status"
    assert slack.strip_mention("x <@UBOT|bot> y", BOT) == "x  y"
    assert slack.strip_mention("<@UOTHER> hi", BOT) == "<@UOTHER> hi"


def test_logical_channel_separates_thread_sessions_but_keeps_parent():
    assert slack.logical_channel("C123", "1700.1", None) == ("C123", None)
    assert slack.logical_channel("C123", "1700.1", "1700.1") == ("C123", None)
    assert slack.logical_channel("C123", "1700.2", "1700.1") == ("C123:1700.1", "C123")


def test_human_message_filters_slack_subtypes():
    assert slack.human_message({"user": "U1"})
    assert slack.human_message({"user": "U1", "subtype": "file_share"})
    assert not slack.human_message({"user": "U1", "subtype": "message_changed"})
    assert not slack.human_message({"user": "U1", "bot_id": "B1"})
    assert not slack.human_message({"subtype": "bot_message", "bot_id": "B1"})


def test_slack_reply_posts_in_thread_and_uploads_files(tmp_path):
    web = FakeWeb()
    path = tmp_path / "answer.txt"
    path.write_text("answer")
    run(slack.SlackReply(web, "C123", "1700.1")("hello", [path]))
    assert web.messages[0] == {"channel": "C123", "text": "hello", "thread_ts": "1700.1"}
    assert web.uploads[0]["channel"] == "C123"
    assert web.uploads[0]["thread_ts"] == "1700.1"
    assert web.uploads[0]["filename"] == "answer.txt"
    assert web.uploads[0]["content"] == b"answer"


class CaptureHandler:
    def __init__(self):
        self.calls = []
        self.allowed = True

    async def handle(self, **kwargs):
        self.calls.append(kwargs)


def event(**kw):
    base = {"type": "app_mention", "user": "U1", "text": f"<@{BOT}> hello", "channel": "C123", "ts": "1700.1"}
    base.update(kw)
    return base


def capture_event(settings, ev, team="T123"):
    handler = CaptureHandler()
    web = FakeWeb()
    names = slack.DisplayNames(web)
    run(slack.handle_message_event(BOT, handler, settings, names, ev, team))
    return handler, web


def test_app_mention_is_translated_to_platform_neutral_ids(settings):
    handler, web = capture_event(settings, event())
    call = handler.calls[0]
    assert call["author_id"] == "U1"
    assert call["guild_id"] == "T123"
    assert call["channel_id"] == "C123"
    assert call["parent_id"] is None
    assert call["display_name"] == "alice"
    assert call["text"] == "hello"
    assert call["mentioned"] is True


def test_slack_thread_gets_a_synthetic_logical_channel(settings):
    handler, _ = capture_event(settings, event(ts="1700.2", thread_ts="1700.1", type="message"))
    call = handler.calls[0]
    assert call["channel_id"] == "C123:1700.1"
    assert call["parent_id"] == "C123"
    assert call["reply"].channel == "C123"
    assert call["reply"].thread_ts == "1700.1"


def test_slack_dm_needs_no_mention_and_has_no_workspace(settings):
    handler, _ = capture_event(settings, event(type="message", channel="D123", channel_type="im", text="hello"), team="T123")
    call = handler.calls[0]
    assert call["guild_id"] is None
    assert call["mentioned"] is False


def test_nonhuman_and_malformed_slack_events_are_ignored(settings):
    for ev in (
        event(user=None),
        event(subtype="message_changed"),
        event(bot_id="B999"),
        event(channel=""),
    ):
        handler, _ = capture_event(settings, ev)
        assert handler.calls == []


def test_real_handler_accepts_a_slack_mention(settings, make_handler):
    slack_settings = replace(settings, platform="slack", allowed_user_ids=frozenset({"U1"}), slack_bot_token="xoxb-test", slack_app_token="xapp-test")
    handler = make_handler(slack_settings)
    web = FakeWeb()
    names = slack.DisplayNames(web)
    run(slack.handle_message_event(BOT, handler, slack_settings, names, event(text=f"<@{BOT}> !enable"), "T123"))
    assert "C123" in handler.state.enabled_channels
    assert "listens in this channel" in web.messages[0]["text"]


def test_mcp_modal_shape_within_slack_limits():
    view = slack.mcp_modal('{"channel":"C123","team":"T123"}')
    assert view["type"] == "modal" and view["callback_id"] == "mcp-add"
    assert len(view["title"]["text"]) <= 24
    assert len(view["blocks"]) == 4
    assert [b["block_id"] for b in view["blocks"]] == ["name", "target", "env", "headers"]
    assert not view["blocks"][0]["optional"] and not view["blocks"][1]["optional"]
    assert view["blocks"][2]["optional"] and view["blocks"][3]["optional"]
    for block in view["blocks"]:
        assert len(block["label"]["text"]) <= 48
        assert 1 <= block["element"]["max_length"] <= 3000


def modal_payload(**values):
    view = slack.mcp_modal(json.dumps({"channel": "C123", "team": "T123"}))
    view["state"] = {"values": {}}
    for key, value in values.items():
        view["state"]["values"][key] = {"value": {"value": value}}
    return {"type": "view_submission", "user": {"id": "U1"}, "view": view}


def test_modal_value_and_metadata():
    payload = modal_payload(name="srv", target="cmd", env="A=b", headers="X: y")
    view = payload["view"]
    assert slack.modal_value(view, "name") == "srv"
    assert slack.modal_value(view, "headers") == "X: y"
    assert slack.modal_metadata(view) == {"channel": "C123", "team": "T123"}
    assert slack.modal_metadata({"private_metadata": "bad json"}) == {}


def test_slash_command_opens_private_modal_for_allowed_user(settings, make_handler):
    h = make_handler(replace(settings, platform="slack", allowed_user_ids=frozenset({"U1"})))
    web = FakeWeb()
    payload = {"command": "/mcp-add", "user_id": "U1", "channel_id": "C123", "team_id": "T123", "trigger_id": "trigger"}
    run(slack.handle_slash_command(h, web, payload))
    assert len(web.modals) == 1
    assert web.modals[0]["trigger_id"] == "trigger"
    assert json.loads(web.modals[0]["view"]["private_metadata"]) == {"channel": "C123", "team": "T123"}
    assert web.ephemeral == []


def test_slash_command_denies_unlisted_user_ephemerally(settings, make_handler):
    h = make_handler(replace(settings, platform="slack", allowed_user_ids=frozenset({"U1"})))
    web = FakeWeb()
    payload = {"command": "/mcp-add", "user_id": "U2", "channel_id": "C123", "team_id": "T123", "trigger_id": "trigger"}
    run(slack.handle_slash_command(h, web, payload))
    assert web.modals == []
    assert web.ephemeral == [{"channel": "C123", "user": "U2", "text": "You are not allowed to use this bot."}]


def test_view_submission_passes_form_values_without_logging_secrets(settings, make_handler):
    h = make_handler(replace(settings, platform="slack", allowed_user_ids=frozenset({"U1"})))
    web = FakeWeb()
    seen = {}

    async def capture(*args):
        seen["args"] = args[:-1]
        await args[-1]("done")

    h.mcp_add_form = capture
    payload = modal_payload(name="srv", target="npx server", env="API_KEY=SECRET", headers="Authorization: Bearer SECRET")
    run(slack.handle_view_submission(h, web, payload))
    assert seen["args"] == ("U1", "T123", "C123", "srv", "npx server", "API_KEY=SECRET", "Authorization: Bearer SECRET")
    assert web.ephemeral == [{"channel": "C123", "user": "U1", "text": "done"}]
