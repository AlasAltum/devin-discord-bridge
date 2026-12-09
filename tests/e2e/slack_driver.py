"""Minimal Slack Web API driver for E2E tests: posts as a bot, polls for threaded bridge replies.

Uses only the Web API, so no Socket Mode connection is needed for the driver. Never logs tokens.
"""
import asyncio

from slack_sdk.web.async_client import AsyncWebClient


class SlackDriverError(Exception):
    pass


class SlackDriver:
    def __init__(self, token: str, channel_id: str, bridge_user_id: str, driver_user_id: str | None = None, bridge_bot_id: str | None = None):
        self.channel_id = channel_id
        self.bridge_user_id = bridge_user_id
        self.bridge_bot_id = bridge_bot_id
        self.driver_user_id = driver_user_id
        self.client = AsyncWebClient(token=token)

    async def close(self):
        if self.client.session is not None:
            await self.client.session.close()

    async def post(self, content: str, attachment: tuple[str, bytes, str] | None = None, thread_ts: str | None = None) -> str:
        """Post in the channel or thread; returns the new message ts. attachment is (filename, bytes, content-type)."""
        if attachment is None:
            response = await self.client.chat_postMessage(channel=self.channel_id, text=content, thread_ts=thread_ts)
            return str(response["ts"])

        filename, blob, _content_type = attachment
        before = await self._latest_ts()
        await self.client.files_upload_v2(
            channel=self.channel_id,
            content=blob,
            filename=filename,
            initial_comment=content,
        )
        deadline = asyncio.get_running_loop().time() + 20
        while asyncio.get_running_loop().time() < deadline:
            response = await self.client.conversations_history(channel=self.channel_id, oldest=before, limit=20)
            for message in response.get("messages", []):
                if self.driver_user_id and message.get("user") != self.driver_user_id:
                    continue
                if any(f.get("name") == filename for f in message.get("files", [])):
                    return str(message["ts"])
            await asyncio.sleep(1)
        raise TimeoutError(f"the Slack file message for {filename} did not appear")

    async def _latest_ts(self) -> str:
        response = await self.client.conversations_history(channel=self.channel_id, limit=1)
        messages = response.get("messages", [])
        return str(messages[0]["ts"]) if messages else "0"

    def _is_bridge_message(self, message: dict) -> bool:
        bridge_ids = {x for x in (self.bridge_user_id, self.bridge_bot_id) if x}
        return bool(bridge_ids.intersection((message.get("user"), message.get("bot_id"))))

    async def bridge_thread_replies(self, thread_ts: str) -> list[dict]:
        """Bridge replies in one thread, oldest first."""
        response = await self.client.conversations_replies(channel=self.channel_id, ts=thread_ts, limit=50)
        return [m for m in response.get("messages", []) if m.get("ts") != thread_ts and self._is_bridge_message(m)]

    async def wait_reply(self, thread_ts: str, timeout: float, poll: float = 1.5, ignore_prefixes=("Working on it",)) -> dict:
        """First substantive bridge reply in a thread. Raises TimeoutError listing what was seen."""
        deadline = asyncio.get_running_loop().time() + timeout
        seen: list[str] = []
        while asyncio.get_running_loop().time() < deadline:
            replies = await self.bridge_thread_replies(thread_ts)
            seen = [m.get("text", "") for m in replies]
            for reply in replies:
                text = reply.get("text", "")
                if not any(text.startswith(prefix) for prefix in ignore_prefixes):
                    return reply
            await asyncio.sleep(poll)
        raise TimeoutError(f"no reply from the bridge within {timeout}s; saw {seen!r}")

    async def wait_thread_silent(self, thread_ts: str, seconds: float = 8) -> None:
        """Assert the bridge stays silent in a thread (used for negative tests)."""
        replies = await self.bridge_thread_replies(thread_ts)
        if replies:
            raise AssertionError(f"expected no reply, got: {replies[0].get('text', '')[:200]}")
        await asyncio.sleep(seconds)
        replies = await self.bridge_thread_replies(thread_ts)
        if replies:
            raise AssertionError(f"expected no reply, got: {replies[0].get('text', '')[:200]}")


async def bot_identity(token: str) -> tuple[str, str | None, str | None]:
    """Return (user_id, bot_id, team_id) for a Slack bot token."""
    client = AsyncWebClient(token=token)
    try:
        response = await client.auth_test()
        return str(response["user_id"]), response.get("bot_id"), response.get("team_id")
    except Exception as e:
        raise SlackDriverError("Slack rejected a bot token") from e
    finally:
        if client.session is not None:
            await client.session.close()
