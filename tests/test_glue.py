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
