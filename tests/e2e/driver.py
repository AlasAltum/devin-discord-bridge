"""Minimal Discord REST driver for E2E tests: posts as a bot, polls for the bridge's replies.

Uses only the REST API, so no gateway intents are needed. Never logs the token.
"""
import asyncio
import json

import aiohttp

API = "https://discord.com/api/v10"


class DriverError(Exception):
    pass


class Driver:
    def __init__(self, token: str, channel_id: int, bridge_id: int):
        self.channel_id = channel_id
        self.bridge_id = bridge_id
        self._session = aiohttp.ClientSession(
            headers={"Authorization": f"Bot {token}"}, timeout=aiohttp.ClientTimeout(total=30)
        )

    async def close(self):
        await self._session.close()

    async def _request(self, method: str, path: str, **kwargs):
        for attempt in range(5):
            async with self._session.request(method, API + path, **kwargs) as r:
                if r.status == 429:
                    wait = float((await r.json()).get("retry_after", 1))
                    await asyncio.sleep(wait + 0.1)
                    continue
                if r.status >= 400:
                    raise DriverError(f"Discord {method} {path} failed with status {r.status}: {(await r.text())[:500]}")
                return await r.json()
        raise DriverError(f"Discord {method} {path}: still rate limited after retries")

    async def post(self, content: str, attachment: tuple[str, bytes, str] | None = None) -> int:
        """Post in the channel; returns the new message id. attachment is (filename, bytes, content-type)."""
        path = f"/channels/{self.channel_id}/messages"
        if attachment is None:
            data = await self._request("POST", path, json={"content": content})
        else:
            filename, blob, content_type = attachment
            form = aiohttp.FormData()
            form.add_field("payload_json", json.dumps({"content": content, "attachments": [{"id": 0, "filename": filename}]}), content_type="application/json")
            form.add_field("files[0]", blob, filename=filename, content_type=content_type)
            data = await self._request("POST", path, data=form)
        return int(data["id"])

    async def bridge_replies(self, after_id: int) -> list[dict]:
        """Messages by the bridge bot posted after the given message id, oldest first."""
        data = await self._request("GET", f"/channels/{self.channel_id}/messages", params={"after": str(after_id), "limit": "50"})
        return sorted((m for m in data if int(m["author"]["id"]) == self.bridge_id), key=lambda m: int(m["id"]))

    async def wait_reply(self, after_id: int, timeout: float, poll: float = 1.5) -> dict:
        """First bridge reply after `after_id`. Raises TimeoutError listing what was seen."""
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            replies = await self.bridge_replies(after_id)
            if replies:
                return replies[0]
            await asyncio.sleep(poll)
        raise TimeoutError(f"no reply from the bridge within {timeout}s")

    async def wait_no_reply(self, after_id: int, seconds: float = 8) -> None:
        """Assert the bridge stays silent (used for negative tests)."""
        replies = await self.bridge_replies(after_id)
        if replies:
            raise AssertionError(f"expected no reply, got: {replies[0].get('content', '')[:200]}")
        await asyncio.sleep(seconds)
        replies = await self.bridge_replies(after_id)
        if replies:
            raise AssertionError(f"expected no reply, got: {replies[0].get('content', '')[:200]}")


async def bot_user_id(token: str) -> int:
    async with aiohttp.ClientSession(headers={"Authorization": f"Bot {token}"}) as s:
        async with s.get(API + "/users/@me") as r:
            if r.status != 200:
                raise DriverError(f"token rejected by Discord (status {r.status})")
            return int((await r.json())["id"])
