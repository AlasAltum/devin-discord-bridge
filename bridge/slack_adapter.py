"""Slack adapter: Socket Mode events, file upload/download, and the private MCP form."""

import asyncio
import json
import logging
import re
import sys
from pathlib import Path

import aiohttp
from slack_sdk.errors import SlackApiError
from slack_sdk.socket_mode.aiohttp import SocketModeClient
from slack_sdk.socket_mode.response import SocketModeResponse
from slack_sdk.web.async_client import AsyncWebClient

from .config import ConfigError, Settings, State
from .devin import Runner
from .handler import Handler
from .images import IncomingFile

log = logging.getLogger("bridge")

GENERIC_ERROR = "Something went wrong. Nothing was logged about your input; try again."
MCP_CALLBACK = "mcp-add"
MCP_COMMAND = "/mcp-add"
ALLOWED_SUBTYPES = {"file_share", "thread_broadcast"}


def strip_mention(content: str, bot_id: str) -> str:
    """Remove Slack's `<@bot>` mention, including the rarely used label form."""
    return re.sub(rf"<@{re.escape(bot_id)}(?:\|[^>]+)?>", "", content).strip()


def logical_channel(channel: str, ts: str, thread_ts: str | None) -> tuple[str, str | None]:
    """Slack threads share the channel ID, so a thread reply gets a synthetic logical channel.
    The parent ID stays the real channel, which makes the thread use the channel's repository."""
    if thread_ts and thread_ts != ts:
        return f"{channel}:{thread_ts}", channel
    return channel, None


def human_message(event: dict) -> bool:
    """True for user messages. File-only messages have subtype file_share and are kept."""
    subtype = event.get("subtype")
    if subtype and subtype not in ALLOWED_SUBTYPES:
        return False
    return bool(event.get("user")) and not event.get("bot_id")


def private_file_reader(url: str, token: str):
    async def read() -> bytes:
        timeout = aiohttp.ClientTimeout(total=60)
        headers = {"Authorization": f"Bearer {token}"}
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            async with session.get(url) as response:
                if response.status != 200:
                    raise OSError(f"download failed with HTTP {response.status}")
                return await response.read()
    return read


def incoming_files(event: dict, token: str) -> list[IncomingFile]:
    files = []
    for item in event.get("files") or []:
        url = item.get("url_private_download") or item.get("url_private")
        if not url:
            continue
        try:
            size = int(item.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        files.append(IncomingFile(item.get("name") or "file", item.get("mimetype"), size, private_file_reader(url, token)))
    return files


class DisplayNames:
    """Small user display-name cache. Falls back to the user ID when users:read is absent."""

    def __init__(self, web: AsyncWebClient):
        self.web = web
        self.cache: dict[str, str] = {}

    async def get(self, user_id: str) -> str:
        if user_id in self.cache:
            return self.cache[user_id]
        name = user_id
        try:
            response = await self.web.users_info(user=user_id)
            profile = (response.get("user") or {}).get("profile") or {}
            name = profile.get("display_name") or profile.get("real_name") or (response.get("user") or {}).get("real_name") or user_id
        except SlackApiError as e:
            log.info("users_info failed for one user: %s", e.response.get("error", "unknown_error"))
        self.cache[user_id] = name
        return name


class SlackReply:
    """The reply callable Handler expects. Answers go into the thread of the triggering message."""

    def __init__(self, web: AsyncWebClient, channel: str, thread_ts: str):
        self.web = web
        self.channel = channel
        self.thread_ts = thread_ts

    async def __call__(self, text: str, files=None) -> None:
        await self.web.chat_postMessage(channel=self.channel, text=text or "(empty)", thread_ts=self.thread_ts)
        for path in files or []:
            try:
                await self.web.files_upload_v2(
                    channel=self.channel,
                    thread_ts=self.thread_ts,
                    file=str(path),
                    filename=Path(path).name,
                )
            except SlackApiError as e:
                await self.web.chat_postMessage(
                    channel=self.channel,
                    text=f"Could not upload `{Path(path).name}`: {e.response.get('error', 'unknown_error')}",
                    thread_ts=self.thread_ts,
                )


async def handle_message_event(bot_id: str, handler: Handler, settings: Settings, names: DisplayNames, event: dict, team_id: str | None) -> None:
    """One Slack message or app_mention event, translated to the platform-independent Handler."""
    if not human_message(event):
        return
    channel = event.get("channel") or ""
    ts = event.get("ts") or ""
    user = event.get("user") or ""
    if not channel or not ts or not user:
        return
    is_dm = event.get("channel_type") == "im" or channel.startswith("D")
    raw_text = event.get("text") or ""
    mentioned = event.get("type") == "app_mention" or f"<@{bot_id}>" in raw_text
    logical, parent = logical_channel(channel, ts, event.get("thread_ts"))
    log.info("message for the bot from user %s in channel %s", user, channel)
    await handler.handle(
        author_id=user,
        guild_id=None if is_dm else team_id,
        channel_id=logical,
        author_is_bot=False,
        display_name=await names.get(user),
        text=strip_mention(raw_text, bot_id),
        reply=SlackReply(names.web, channel, event.get("thread_ts") or ts),
        attachments=incoming_files(event, settings.slack_bot_token or ""),
        mentioned=mentioned,
        parent_id=parent,
        channel_name=None,
    )


def _input_block(block_id: str, label: str, *, multiline: bool, optional: bool, max_length: int, placeholder: str) -> dict:
    element = {
        "type": "plain_text_input",
        "action_id": "value",
        "multiline": multiline,
        "max_length": max_length,
        "placeholder": {"type": "plain_text", "text": placeholder},
    }
    return {
        "type": "input",
        "block_id": block_id,
        "optional": optional,
        "label": {"type": "plain_text", "text": label},
        "element": element,
    }


def mcp_modal(private_metadata: str) -> dict:
    """Slack modal equivalent of Discord's private MCP form."""
    return {
        "type": "modal",
        "callback_id": MCP_CALLBACK,
        "private_metadata": private_metadata,
        "title": {"type": "plain_text", "text": "Add MCP server"},
        "submit": {"type": "plain_text", "text": "Add"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            _input_block("name", "Name", multiline=False, optional=False, max_length=40, placeholder="server-name"),
            _input_block("target", "URL or command", multiline=True, optional=False, max_length=1000, placeholder="https://host/mcp  or  npx -y @scope/pkg"),
            _input_block("env", "Environment (KEY=VALUE per line)", multiline=True, optional=True, max_length=2000, placeholder="API_KEY=value"),
            _input_block("headers", "HTTP headers (Name: value per line)", multiline=True, optional=True, max_length=2000, placeholder="Authorization: Bearer value"),
        ],
    }


def modal_value(view: dict, block_id: str) -> str:
    return ((view.get("state") or {}).get("values") or {}).get(block_id, {}).get("value", {}).get("value") or ""


def modal_metadata(view: dict) -> dict:
    try:
        data = json.loads(view.get("private_metadata") or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def command_reply(web: AsyncWebClient, channel: str, user: str, text: str) -> None:
    """Private when Slack supports ephemeral messages there; a normal message in a DM."""
    if channel.startswith("D"):
        await web.chat_postMessage(channel=channel, text=text)
    else:
        await web.chat_postEphemeral(channel=channel, user=user, text=text)


async def handle_slash_command(handler: Handler, web: AsyncWebClient, payload: dict) -> None:
    if payload.get("command") != MCP_COMMAND:
        return
    user = payload.get("user_id") or ""
    channel = payload.get("channel_id") or ""
    team = payload.get("team_id") or ""
    if not user or not channel:
        return
    if not handler.is_allowed(user, None if channel.startswith("D") else team, channel):
        await command_reply(web, channel, user, "You are not allowed to use this bot.")
        return
    metadata = json.dumps({"channel": channel, "team": team}, separators=(",", ":"))
    try:
        await web.views_open(trigger_id=payload.get("trigger_id"), view=mcp_modal(metadata))
    except SlackApiError as e:
        log.error("opening the MCP form failed: %s", e.response.get("error", "unknown_error"))
        await command_reply(web, channel, user, GENERIC_ERROR)


async def handle_view_submission(handler: Handler, web: AsyncWebClient, payload: dict) -> None:
    view = payload.get("view") or {}
    if view.get("callback_id") != MCP_CALLBACK:
        return
    user = (payload.get("user") or {}).get("id") or ""
    meta = modal_metadata(view)
    channel = meta.get("channel") or ""
    team = meta.get("team") or ""
    if not user or not channel:
        return

    async def reply(text: str, files=None) -> None:
        await command_reply(web, channel, user, text)

    await handler.mcp_add_form(
        user,
        None if channel.startswith("D") else team,
        channel,
        modal_value(view, "name"),
        modal_value(view, "target"),
        modal_value(view, "env"),
        modal_value(view, "headers"),
        reply,
    )


async def run() -> None:
    settings = Settings.from_env()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    state = State.load(settings.state_file, settings.default_model)
    handler = Handler(settings, state, Runner(settings))
    web = AsyncWebClient(token=settings.slack_bot_token)
    identity = await web.auth_test()
    bot_id = identity.get("user_id")
    if not bot_id:
        raise RuntimeError("Slack auth.test did not return a bot user ID")
    client = SocketModeClient(app_token=settings.slack_app_token, web_client=web)
    # The socket client retries forever on an invalid app-level token. Ask for the
    # first URL ourselves so a bad token fails at startup instead of retrying forever.
    client.wss_uri = await client.issue_new_wss_url()
    names = DisplayNames(web)

    async def process(socket_client: SocketModeClient, req) -> None:
        if req.envelope_id:
            await socket_client.send_socket_mode_response(SocketModeResponse(envelope_id=req.envelope_id))
        try:
            if req.type == "events_api":
                event = (req.payload or {}).get("event") or {}
                if event.get("type") in ("message", "app_mention"):
                    await handle_message_event(bot_id, handler, settings, names, event, (req.payload or {}).get("team_id"))
            elif req.type == "slash_commands":
                await handle_slash_command(handler, web, req.payload or {})
            elif req.type == "interactive" and (req.payload or {}).get("type") == "view_submission":
                await handle_view_submission(handler, web, req.payload or {})
        except Exception as e:  # one malformed or failed event must not kill the socket loop; never log payload values
            log.error("Slack request processing failed: %s", type(e).__name__)

    client.socket_mode_request_listeners.append(process)
    await client.connect()
    log.info("connected to Slack as user %s", bot_id)
    try:
        await asyncio.Event().wait()
    finally:
        await client.close()


def main() -> None:
    try:
        asyncio.run(run())
    except ConfigError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(2)
    except SlackApiError as e:
        error = e.response.get("error", "unknown_error") if e.response is not None else "unknown_error"
        print(f"ERROR: Slack authentication or connection failed: {error}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
