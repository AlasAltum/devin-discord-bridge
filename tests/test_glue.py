import asyncio

import discord

import bridge.discord_adapter as glue


def test_modal_fields_within_discord_limits(make_handler):
    async def build():
        return glue.McpAddModal(make_handler())

    modal = asyncio.run(build())
    assert len(modal.title) <= 45
    assert len(modal.children) == 4
    name, target, env, headers = modal.children
    assert name.required and target.required
    assert not env.required and not headers.required
    assert name.style == discord.TextStyle.short
    for item in modal.children:
        assert len(item.label) <= 45
        assert 1 <= item.max_length <= 4000
        assert item.placeholder is None or len(item.placeholder) <= 100

class _Response:
    def __init__(self):
        self.sent = []
        self.modal = None
    async def send_message(self, text, ephemeral=False):
        self.sent.append((text, ephemeral))
    async def send_modal(self, modal):
        self.modal = modal
class _Interaction:
    def __init__(self, user_id, guild_id=None, channel_id=100):
        from types import SimpleNamespace
        self.user = SimpleNamespace(id=user_id)
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.response = _Response()
def _run(handler, interaction):
    async def go():
        await glue.mcp_add_command(handler, interaction)
    asyncio.run(go())
def test_mcp_add_opens_form_for_allowed_user(make_handler):
    i = _Interaction(user_id=1)
    _run(make_handler(), i)
    assert isinstance(i.response.modal, glue.McpAddModal)
    assert i.response.sent == []
def test_mcp_add_refuses_unlisted_user_without_form(make_handler):
    i = _Interaction(user_id=2)
    _run(make_handler(), i)
    assert i.response.modal is None
    assert i.response.sent == [("You are not allowed to use this bot.", True)]
def test_mcp_add_respects_channel_allow_list(settings, make_handler):
    from dataclasses import replace
    h = make_handler(replace(settings, allowed_guild_ids=frozenset({5}), allowed_channel_ids=frozenset({100})))
    ok, wrong = _Interaction(1, guild_id=5, channel_id=100), _Interaction(1, guild_id=5, channel_id=101)
    _run(h, ok)
    _run(h, wrong)
    assert ok.response.modal is not None
    assert wrong.response.modal is None and wrong.response.sent[0][1] is True


def test_strip_mention_removes_only_the_bot_mention():
    assert glue.strip_mention("<@42> !status", 42) == "!status"
    assert glue.strip_mention("<@!42> fix <@7> this", 42) == "fix <@7> this"
    assert glue.strip_mention("no mention", 42) == "no mention"
    assert glue.strip_mention("<@&900> do it <@&901>", 42, {900}) == "do it <@&901>"


def test_busy_presence_is_do_not_disturb_with_queue_count():
    status, activity = glue.busy_presence(True, 0)
    assert status == discord.Status.dnd and activity.name == "Working on a task"
    assert glue.busy_presence(True, 3)[1].name == "Working on a task (+3 queued)"
    assert glue.busy_presence(False, 0) == (discord.Status.online, None)


# --- whole message path with fake Discord objects ---

from types import SimpleNamespace as NS

BOT_ID, MY_ROLE = 42, 900


class FakeMessage:
    def __init__(self, content, *, user=1, guild=7, channel=100, mentions=(), role_mentions=(), bot=False, attachments=()):
        self.content = content
        self.author = NS(id=user, bot=bot, display_name="alice")
        self.guild = NS(id=guild, me=NS(roles=[NS(id=guild), NS(id=MY_ROLE)])) if guild else None
        self.channel = NS(id=channel, name="general", typing=_Typing)
        self.mentions = [NS(id=i) for i in mentions]
        self.role_mentions = [NS(id=i) for i in role_mentions]
        self.attachments = list(attachments)
        self.sent = []

    async def reply(self, text, mention_author=False, files=()):
        self.sent.append(text)


class _Typing:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def deliver(handler, message):
    asyncio.run(glue.handle_message(BOT_ID, handler, message))
    return message.sent


def test_user_mention_reaches_the_bot(make_handler):
    h = make_handler()
    deliver(h, FakeMessage(f"<@{BOT_ID}> !enable", mentions=[BOT_ID]))
    assert "100" in h.state.enabled_channels


def test_role_mention_of_the_bot_works_too(make_handler):
    h = make_handler()
    sent = deliver(h, FakeMessage(f"<@&{MY_ROLE}> !enable", role_mentions=[MY_ROLE]))
    assert "listens in this channel" in sent[0] and "100" in h.state.enabled_channels


def test_other_roles_and_users_are_not_the_bot(make_handler):
    h = make_handler()
    assert deliver(h, FakeMessage("<@&555> !enable", role_mentions=[555])) == []
    assert deliver(h, FakeMessage("<@77> !enable", mentions=[77])) == []
    assert deliver(h, FakeMessage("!enable")) == []
    assert h.state.enabled_channels == set()


def test_plain_prompt_after_a_role_mention_runs_devin(make_handler):
    h = make_handler()
    deliver(h, FakeMessage(f"<@{BOT_ID}> !enable", mentions=[BOT_ID]))
    sent = deliver(h, FakeMessage(f"<@&{MY_ROLE}> Can you do it?", role_mentions=[MY_ROLE]))
    assert sent == ["fake devin output"]


def test_direct_message_needs_no_mention_and_bots_are_ignored(make_handler):
    h = make_handler()
    assert deliver(h, FakeMessage("hello", guild=None, channel=55)) == ["fake devin output"]
    assert deliver(h, FakeMessage(f"<@{BOT_ID}> hi", mentions=[BOT_ID], bot=True)) == []


def test_allow_listed_driver_bot_passes_the_gateway_check(settings, make_handler):
    from dataclasses import replace
    h = make_handler(replace(settings, allowed_user_ids=frozenset({1, 9}), allowed_bot_ids=frozenset({9})))
    assert deliver(h, FakeMessage("hello", user=9, guild=None, channel=55, bot=True)) == ["fake devin output"]
    assert deliver(h, FakeMessage("hello", user=8, guild=None, channel=55, bot=True)) == []
