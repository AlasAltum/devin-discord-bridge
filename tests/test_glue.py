import asyncio

import discord

import bridge.__main__ as glue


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


def test_busy_presence_is_do_not_disturb_with_queue_count():
    status, activity = glue.busy_presence(True, 0)
    assert status == discord.Status.dnd and activity.name == "Working on a task"
    assert glue.busy_presence(True, 3)[1].name == "Working on a task (+3 queued)"
    assert glue.busy_presence(False, 0) == (discord.Status.online, None)
