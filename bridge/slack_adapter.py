"""Slack adapter: connects the platform-independent Handler to Slack Socket Mode.

Socket Mode keeps the deployment outbound-only, like the Discord gateway adapter.
The user experience follows Devin's Slack integration: every request becomes a
thread, the user's message gets progress/result reactions, and follow-up messages
in a thread where the bot participates continue the same Devin session.
"""

import asyncio
import json
import logging
import re
import sys
from collections import deque
from pathlib import Path

import aiohttp
from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler
from slack_bolt.async_app import AsyncApp
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient

from .config import ConfigError, Settings, State
from .devin import Runner
from .handler import Handler
from .images import IncomingFile
from .text import parse_command

log = logging.getLogger("bridge.slack")

GENERIC_ERROR = "Something went wrong. Nothing was logged about your input; try again."
CHANNEL_COMMANDS = {"enable", "disable", "git-clone"}
BOT_MENTION_RE = "<@{}>"


def _modal_view(private_metadata: str) -> dict:
    """Slack modal equivalent of Discord's private `/mcp-add` form."""
    def input_block(block_id: str, label: str, placeholder: str, multiline: bool = False, optional: bool = False, max_length: int | None = None) -> dict:
        element = {
            "type": "plain_text_input",
            "action_id": "value",
            "multiline": multiline,
            "placeholder": {"type": "plain_text", "text": placeholder},
        }
        if max_length is not None:
            element["max_length"] = max_length
        return {
            "type": "input",
            "block_id": block_id,
            "optional": optional,
            "label": {"type": "plain_text", "text": label},
            "element": element,
        }

    return {
        "type": "modal",
        "callback_id": "mcp-add",
        "private_metadata": private_metadata,
        "title": {"type": "plain_text", "text": "Add MCP server"},
        "submit": {"type": "plain_text", "text": "Add"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            input_block("name", "Name", "server-name", max_length=40),
            input_block("target", "URL or command", "https://host/mcp  or  npx -y @scope/pkg", multiline=True, max_length=1000),
            input_block("env", "Environment (KEY=VALUE per line)", "API_KEY=value", multiline=True, optional=True, max_length=2000),
            input_block("headers", "HTTP headers (Name: value per line)", "Authorization: Bearer value", multiline=True, optional=True, max_length=2000),
        ],
    }


def _view_value(view: dict, block_id: str) -> str:
    return view["state"]["values"][block_id]["value"].get("value") or ""


class SlackAdapter:
    """Owns the Slack-specific transport and translates it to Handler calls."""

    def __init__(self, settings: Settings, state: State, runner: Runner):
        self.settings = settings
        self.handler = Handler(settings, state, runner)
        self.client = AsyncWebClient(token=settings.messaging_token, base_url=settings.slack_api_base_url)
        self.app = AsyncApp(token=settings.messaging_token, client=self.client)
        self.bot_user_id: str | None = None
        self.bot_id: str | None = None
        self._display_names: dict[str, str] = {}
        self._channel_names: dict[str, str] = {}
        self._threads_with_bot: set[tuple[str, str]] = set()
        self._seen_events: set[tuple] = set()
        self._seen_order: deque[tuple] = deque()
        self._register_listeners()

    def _register_listeners(self) -> None:
        @self.app.event("app_mention")
        async def app_mention(event, body):
            self._spawn(self._process_message_event(event, mention_event=True, team_id=body.get("team_id")))

        @self.app.event("message")
        async def message(event, body):
            self._spawn(self._process_message_event(event, mention_event=False, team_id=body.get("team_id")))

        @self.app.command("/mcp-add")
        async def mcp_add(ack, body, client):
            await self._mcp_add_command(ack, body, client)

        @self.app.view("mcp-add")
        async def mcp_add_submission(ack, body, view, client):
            await self._mcp_add_submission(ack, body, view, client)

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)

        def done(t: asyncio.Task) -> None:
            try:
                t.result()
            except asyncio.CancelledError:
                pass
            except Exception as e:  # event handlers must never kill the socket loop
                log.error("Slack event failed: %s", type(e).__name__)

        task.add_done_callback(done)

    def _event_key(self, event: dict) -> tuple:
        return (
            event.get("client_msg_id") or "",
            event.get("channel") or "",
            event.get("ts") or event.get("event_ts") or "",
            event.get("user") or event.get("bot_id") or "",
        )

    def _already_seen(self, event: dict) -> bool:
        """Drop duplicate Socket Mode deliveries and message/app_mention duplicates."""
        key = self._event_key(event)
        if key in self._seen_events:
            return True
        self._seen_events.add(key)
        self._seen_order.append(key)
        while len(self._seen_order) > 1000:
            self._seen_events.discard(self._seen_order.popleft())
        return False

    async def _process_message_event(self, event: dict, *, mention_event: bool, team_id: str | None = None) -> None:
        if self._already_seen(event):
            return
        subtype = event.get("subtype")
        if subtype and subtype not in ("file_share", "bot_message"):
            return
        channel = event.get("channel") or ""
        if not channel:
            return
        user = event.get("user") or ""
        bot_message = bool(event.get("bot_id")) or subtype == "bot_message"
        if not user and bot_message:
            user = event.get("bot_id") or ""
        own_ids = {x for x in (self.bot_user_id, self.bot_id) if x}
        if not user or user in own_ids or event.get("bot_id") in own_ids:
            return

        text = event.get("text") or ""
        mention = BOT_MENTION_RE.format(self.bot_user_id or "\x00")
        mentioned = mention_event or mention in text
        if mention in text:
            text = re.sub(rf"<@!?{re.escape(self.bot_user_id or '')}>", "", text).strip()

        ts = event.get("ts") or event.get("event_ts") or ""
        thread_root = event.get("thread_ts") or ts
        in_thread = bool(event.get("thread_ts") and event.get("thread_ts") != ts)
        is_dm = event.get("channel_type") == "im" or channel.startswith("D")

        if not is_dm and not mentioned:
            if not in_thread or not await self._thread_has_bot(channel, thread_root):
                return

        team = team_id or event.get("team") or event.get("team_id")
        if not is_dm and not team:
            return  # workspace events without a team cannot be allow-listed; fail closed
        command = parse_command(text) if text.strip() else None
        if is_dm:
            conversation_id, parent_id = channel, None
        elif command is not None and command[0] in CHANNEL_COMMANDS:
            # Channel-management commands always act on the Slack channel itself.
            conversation_id, parent_id = channel, None
        else:
            # Slack threads share the channel id. A synthetic conversation key gives
            # each request thread its own Devin session while parent_id still points
            # at the enabled Slack channel and therefore at its repository.
            conversation_id, parent_id = f"{channel}:{thread_root}", channel

        attachments = self._incoming_files(event)
        if not text.strip() and not attachments:
            return
        if bot_message and user not in self.settings.allowed_bot_ids:
            return
        if not self.handler.is_allowed(user, team, channel):
            return
        author_is_bot = bot_message
        display_name = await self._display_name(user)
        channel_name = None if is_dm else await self._channel_name(channel)
        thread_ts = thread_root if not is_dm or in_thread else None
        if not is_dm and mentioned:
            self._threads_with_bot.add((channel, thread_root))

        async def reply(response_text: str, files=None) -> None:
            await self._reply(channel, thread_ts, response_text, files)

        progress_reaction = "hourglass_flowing_sand"
        result_reaction = "x"
        reaction_added = await self._react(channel, ts, progress_reaction, add=True)
        try:
            if command is None and (text.strip() or attachments):
                await self._reply(channel, thread_ts, "Working on it…")
            await self.handler.handle(
                author_id=user,
                guild_id=team,
                channel_id=conversation_id,
                author_is_bot=author_is_bot,
                display_name=display_name,
                text=text,
                reply=reply,
                attachments=attachments,
                # The transport has already enforced the engagement rule: an
                # @mention, a DM, or a reply in a thread where the bot participates.
                mentioned=True,
                parent_id=parent_id,
                channel_name=channel_name,
                access_channel_id=channel,
            )
            result_reaction = "white_check_mark"
        except Exception as e:
            log.error("handling Slack message failed: %s", type(e).__name__)
            try:
                await reply(GENERIC_ERROR)
            except Exception:
                pass
            result_reaction = "x"
        finally:
            if reaction_added:
                await self._react(channel, ts, progress_reaction, add=False)
            await self._react(channel, ts, result_reaction, add=True)

    def _incoming_files(self, event: dict) -> list[IncomingFile]:
        files = []
        for item in event.get("files") or []:
            url = item.get("url_private_download") or item.get("url_private")
            if not url:
                continue

            async def read(url=url):
                headers = {"Authorization": f"Bearer {self.settings.messaging_token}"}
                async with aiohttp.ClientSession(headers=headers) as session:
                    async with session.get(url) as response:
                        response.raise_for_status()
                        return await response.read()

            files.append(IncomingFile(
                item.get("name") or item.get("title") or "file",
                item.get("mimetype"),
                int(item.get("size") or 0),
                read,
            ))
        return files

    async def _reply(self, channel: str, thread_ts: str | None, text: str, files=None) -> None:
        files = list(files or [])
        if thread_ts:
            self._threads_with_bot.add((channel, thread_ts))
        if not files:
            await self.client.chat_postMessage(channel=channel, thread_ts=thread_ts, text=text or "(no output)", mrkdwn=True)
            return

        first, *rest = files
        await self._upload_file(channel, thread_ts, first, text)
        for path in rest:
            await self._upload_file(channel, thread_ts, path, "(more files)")

    async def _upload_file(self, channel: str, thread_ts: str | None, path: Path, comment: str) -> None:
        try:
            await self.client.files_upload_v2(
                channel=channel,
                thread_ts=thread_ts,
                file=str(path),
                filename=path.name,
                initial_comment=comment,
            )
        except Exception as e:
            log.warning("Slack file upload failed: %s", type(e).__name__)
            await self.client.chat_postMessage(
                channel=channel,
                thread_ts=thread_ts,
                text=f"{comment}\n(attachment `{path.name}` could not be uploaded)",
                mrkdwn=True,
            )

    async def _react(self, channel: str, ts: str, name: str, *, add: bool) -> bool:
        if not ts:
            return False
        try:
            if add:
                await self.client.reactions_add(channel=channel, timestamp=ts, name=name)
            else:
                await self.client.reactions_remove(channel=channel, timestamp=ts, name=name)
            return True
        except SlackApiError as e:
            # Missing reactions scopes or Slack's eventual consistency must not lose the answer.
            log.info("Slack reaction %s failed: %s", name, type(e).__name__)
            return False
        except Exception as e:
            log.info("Slack reaction %s failed: %s", name, type(e).__name__)
            return False

    async def _thread_has_bot(self, channel: str, thread_ts: str) -> bool:
        key = (channel, thread_ts)
        if key in self._threads_with_bot:
            return True
        try:
            response = await self.client.conversations_replies(channel=channel, ts=thread_ts, limit=100)
        except Exception as e:
            log.info("could not inspect Slack thread: %s", type(e).__name__)
            return False
        own_ids = {x for x in (self.bot_user_id, self.bot_id) if x}
        for message in response.get("messages", []):
            if own_ids.intersection((message.get("user"), message.get("bot_id"))):
                self._threads_with_bot.add(key)
                return True
        return False

    async def _display_name(self, user: str) -> str:
        if user in self._display_names:
            return self._display_names[user]
        try:
            response = await self.client.users_info(user=user)
            profile = response.get("user", {}).get("profile", {})
            name = profile.get("display_name") or profile.get("real_name") or response.get("user", {}).get("name") or user
        except Exception:
            name = user
        self._display_names[user] = name
        return name

    async def _channel_name(self, channel: str) -> str | None:
        if channel in self._channel_names:
            return self._channel_names[channel]
        try:
            response = await self.client.conversations_info(channel=channel)
            name = response.get("channel", {}).get("name")
        except Exception:
            name = None
        if name:
            self._channel_names[channel] = name
        return name

    async def _mcp_add_command(self, ack, body: dict, client: AsyncWebClient) -> None:
        user = body.get("user_id") or ""
        team = body.get("team_id")
        channel = body.get("channel_id") or ""
        if not self.handler.is_allowed(user, team, channel):
            await ack(text="You are not allowed to use this bot.", response_type="ephemeral")
            return
        await ack()
        metadata = json.dumps({"channel": channel, "team": team}, separators=(",", ":"))
        await client.views_open(trigger_id=body.get("trigger_id"), view=_modal_view(metadata))

    async def _mcp_add_submission(self, ack, body: dict, view: dict, client: AsyncWebClient) -> None:
        await ack()
        try:
            metadata = json.loads(view.get("private_metadata") or "{}")
        except ValueError:
            metadata = {}
        user = body.get("user", {}).get("id") or ""
        channel = metadata.get("channel") or ""
        team = metadata.get("team") or body.get("team", {}).get("id")

        async def reply(text: str, files=None) -> None:
            if channel.startswith("D"):
                await client.chat_postMessage(channel=channel, text=text, mrkdwn=True)
            else:
                await client.chat_postEphemeral(channel=channel, user=user, text=text)

        await self.handler.mcp_add_form(
            user,
            team,
            channel,
            _view_value(view, "name"),
            _view_value(view, "target"),
            _view_value(view, "env"),
            _view_value(view, "headers"),
            reply,
        )

    async def run(self) -> None:
        auth = await self.client.auth_test()
        self.bot_user_id = auth.get("user_id")
        self.bot_id = auth.get("bot_id")
        log.info("connected to Slack as user %s", self.bot_user_id or "?")
        socket_handler = AsyncSocketModeHandler(self.app, self.settings.slack_app_token, web_client=self.client)
        await socket_handler.start_async()


def main() -> None:
    try:
        settings = Settings.from_env()
    except ConfigError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(2)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    state = State.load(settings.state_file, settings.default_model)
    adapter = SlackAdapter(settings, state, Runner(settings))
    try:
        asyncio.run(adapter.run())
    except KeyboardInterrupt:
        pass
    except SlackApiError as e:
        print(f"ERROR: Slack rejected the credentials or API request: {e.response.get('error', 'unknown_error')}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
