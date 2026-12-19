"""Discord adapter: connects the platform-independent Handler to Discord."""

import logging
import re
import sys

import discord

from .config import ConfigError, Settings, State
from .devin import Runner
from .handler import Handler
from .images import IncomingFile


log = logging.getLogger("bridge")
GENERIC_ERROR = "Something went wrong. Nothing was logged about your input; try again."
class McpAddModal(discord.ui.Modal, title="Add MCP server"):
    """Private form for MCP servers that need secrets (env values, headers, URL tokens)."""
    def __init__(self, handler: Handler):
        super().__init__()
        self.handler = handler
        self.name = discord.ui.TextInput(label="Name", style=discord.TextStyle.short, max_length=40)
        self.target = discord.ui.TextInput(
            label="URL or command",
            style=discord.TextStyle.paragraph,
            max_length=1000,
            placeholder="https://host/mcp  or  npx -y @scope/pkg",
        )
        self.env = discord.ui.TextInput(
            label="Environment (KEY=VALUE per line)",
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=2000,
            placeholder="API_KEY=value",
        )
        self.headers = discord.ui.TextInput(
            label="HTTP headers (Name: value per line)",
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=2000,
            placeholder="Authorization: Bearer value",
        )
        for item in (self.name, self.target, self.env, self.headers):
            self.add_item(item)
    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        async def reply(text: str, files=None) -> None:
            await interaction.followup.send(text, ephemeral=True)
        await self.handler.mcp_add_form(
            str(interaction.user.id),
            str(interaction.guild_id) if interaction.guild_id is not None else None,
            str(interaction.channel_id),
            self.name.value,
            self.target.value,
            self.env.value,
            self.headers.value,
            reply,
        )
    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.error("mcp-add form failed: %s", type(error).__name__)  # never log values
        try:
            if interaction.response.is_done():
                await interaction.followup.send(GENERIC_ERROR, ephemeral=True)
            else:
                await interaction.response.send_message(GENERIC_ERROR, ephemeral=True)
        except discord.HTTPException:
            pass
def busy_presence(busy: bool, queued: int) -> tuple[discord.Status, discord.Activity | None]:
    """Status shown in the member list: do-not-disturb with an activity while working, online when free."""
    if not busy:
        return discord.Status.online, None
    text = "Working on a task" + (f" (+{queued} queued)" if queued else "")
    return discord.Status.dnd, discord.Game(name=text)


def my_role_ids(message) -> set[int]:
    """IDs of the bot's own roles in the message's server (Discord creates one role per bot)."""
    guild = message.guild
    me = getattr(guild, "me", None)
    return {r.id for r in getattr(me, "roles", [])} if guild is not None else set()


def bot_mentioned(message, bot_id: int) -> bool:
    """True when the message mentions the bot, either as a user (@bot) or through its role."""
    if any(m.id == bot_id for m in message.mentions):
        return True
    return bool(my_role_ids(message) & {r.id for r in message.role_mentions})


def strip_mention(content: str, bot_id: int, role_ids=()) -> str:
    """Remove the @mention of the bot (user or role form) from a message."""
    content = re.sub(rf"<@!?{bot_id}>", "", content)
    for role_id in role_ids:
        content = content.replace(f"<@&{role_id}>", "")
    return content.strip()


async def handle_message(bot_id: int, handler: Handler, message) -> None:
    """One Discord message: server channels need a mention of the bot, direct messages do not."""
    if message.author.bot and str(message.author.id) not in {str(i) for i in handler.settings.allowed_bot_ids}:
        return
    in_guild = message.guild is not None
    mentioned = bot_mentioned(message, bot_id)
    if in_guild and not mentioned:
        return
    log.info("message for the bot from user %s in channel %s", message.author.id, message.channel.id)
    async def reply(text: str, files=None) -> None:
        attachments = [discord.File(str(f)) for f in files] if files else []
        await message.reply(text, mention_author=False, files=attachments)
    async with message.channel.typing():
        await handler.handle(
            author_id=str(message.author.id),
            guild_id=str(message.guild.id) if in_guild else None,
            channel_id=str(message.channel.id),
            author_is_bot=message.author.bot,
            display_name=message.author.display_name,
            text=strip_mention(message.content, bot_id, my_role_ids(message)),
            reply=reply,
            attachments=[IncomingFile(a.filename, a.content_type, a.size, a.read) for a in message.attachments],
            mentioned=mentioned,
            parent_id=str(getattr(message.channel, "parent_id")) if getattr(message.channel, "parent_id", None) is not None else None,
            channel_name=getattr(message.channel, "name", None),
        )


async def mcp_add_command(handler: Handler, interaction: discord.Interaction) -> None:
    """Slash command `/mcp-add`: allow-list check, then open the private form."""
    if not handler.is_allowed(str(interaction.user.id), str(interaction.guild_id) if interaction.guild_id is not None else None, str(interaction.channel_id)):
        await interaction.response.send_message("You are not allowed to use this bot.", ephemeral=True)
        return
    await interaction.response.send_modal(McpAddModal(handler))
def main() -> None:
    try:
        settings = Settings.from_env()
    except ConfigError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(2)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    state = State.load(settings.state_file, settings.default_model)
    handler = Handler(settings, state, Runner(settings))

    intents = discord.Intents.default()
    intents.message_content = True
    client = discord.Client(intents=intents, allowed_mentions=discord.AllowedMentions.none())

    tree = discord.app_commands.CommandTree(client)
    async def set_presence(busy: bool, queued: int) -> None:
        status, activity = busy_presence(busy, queued)
        await client.change_presence(status=status, activity=activity)

    handler.presence = set_presence

    @client.event
    async def on_ready() -> None:
        log.info("connected to Discord as user %s", client.user.id if client.user else "?")
        await handler._refresh_presence()  # a restart while idle clears any old status

    @client.event
    async def setup_hook() -> None:
        try:
            await tree.sync()
        except discord.HTTPException as e:
            log.error("slash command sync failed: %s", type(e).__name__)
    @tree.command(name="mcp-add", description="Add an MCP server that needs secrets (opens a private form)")
    async def mcp_add(interaction: discord.Interaction) -> None:
        await mcp_add_command(handler, interaction)
    @client.event
    async def on_message(message: discord.Message) -> None:
        if client.user is not None:
            await handle_message(client.user.id, handler, message)

    try:
        client.run(settings.discord_token, log_handler=None)
    except discord.PrivilegedIntentsRequired:
        print(
            "ERROR: enable the Message Content intent for this bot in the Discord Developer "
            "Portal (Bot > Privileged Gateway Intents).",
            file=sys.stderr,
        )
        sys.exit(2)
    except discord.LoginFailure:
        print("ERROR: Discord rejected DISCORD_BOT_TOKEN.", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
