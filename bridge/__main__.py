"""Entry point: connects the Handler to Discord. The only module importing discord."""

import logging
import sys

import discord

from .config import ConfigError, Settings, State
from .devin import Runner
from .handler import Handler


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

    @client.event
    async def on_message(message: discord.Message) -> None:
        async def reply(text: str, files=None) -> None:
            attachments = [discord.File(str(f)) for f in files] if files else []
            await message.reply(text, mention_author=False, files=attachments)

        async with message.channel.typing():
            await handler.handle(
                author_id=message.author.id,
                guild_id=message.guild.id if message.guild else None,
                channel_id=message.channel.id,
                author_is_bot=message.author.bot,
                display_name=message.author.display_name,
                text=message.content,
                reply=reply,
            )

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
