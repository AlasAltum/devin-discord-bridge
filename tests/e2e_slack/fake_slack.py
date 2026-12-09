"""In-memory Slack Web API + Socket Mode server used by the local E2E suite.

It implements the small Slack surface the bridge uses. The bridge connects to it
with the unmodified slack-sdk Socket Mode client, so the test covers real HTTP
and websocket transport without Slack credentials.
"""

import asyncio
import json
import secrets
from urllib.parse import parse_qsl

from aiohttp import WSMsgType, web

BOT_USER = "UBOT123"
BOT_ID = "BBOT123"
TEAM = "TTEAM1"
USER = "UUSER1"
CHANNEL = "CCHANNEL1"
CHANNEL_NAME = "devin-bridge-test"


async def _params(request: web.Request) -> dict:
    # Slack SDK methods mix query parameters, JSON bodies and form-encoded bodies.
    params = dict(request.query)
    if request.method == "GET":
        return params
    raw = await request.read()
    if not raw:
        return params
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            params.update(data)
        return params
    except (UnicodeDecodeError, ValueError):
        params.update(dict(parse_qsl(raw.decode(errors="replace"))))
        return params


class FakeSlackServer:
    def __init__(self):
        self.messages: list[dict] = []
        self.ephemeral: list[dict] = []
        self.reactions: list[dict] = []
        self.views_opened: list[dict] = []
        self.uploads: list[dict] = []
        self.socket_acks: list[dict] = []
        self.files_info_calls: list[str] = []
        self.channel_messages: dict[str, dict[str, dict]] = {CHANNEL: {}}
        self._sockets: set[web.WebSocketResponse] = set()
        self._socket_connected = asyncio.Event()
        self._counter = 0
        self._runner: web.AppRunner | None = None
        self.port: int | None = None

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/ws", self.websocket)
        app.router.add_post("/upload/{file_id}", self.upload_file)
        app.router.add_get("/files/{name}", self.download_file)
        app.router.add_route("*", "/api/{method}", self.api)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for ws in list(self._sockets):
            await ws.close()
        if self._runner is not None:
            await self._runner.cleanup()

    @property
    def api_base(self) -> str:
        return f"http://127.0.0.1:{self.port}/api/"

    def _ws_url(self, request: web.Request) -> str:
        return f"ws://{request.host}/ws"

    def _ts(self) -> str:
        self._counter += 1
        return f"1700000000.{self._counter:06d}"

    def _record_message(self, channel: str, message: dict) -> None:
        self.channel_messages.setdefault(channel, {})[message["ts"]] = message

    async def websocket(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self._sockets.add(ws)
        self._socket_connected.set()
        try:
            async for item in ws:
                if item.type == WSMsgType.TEXT:
                    try:
                        data = json.loads(item.data)
                    except ValueError:
                        continue
                    if "envelope_id" in data:
                        self.socket_acks.append(data)
        finally:
            self._sockets.discard(ws)
        return ws

    async def wait_socket(self, timeout: float = 10) -> None:
        await asyncio.wait_for(self._socket_connected.wait(), timeout)

    async def api(self, request: web.Request) -> web.Response:
        method = request.match_info["method"]
        params = await _params(request)
        if method == "apps.connections.open":
            return web.json_response({"ok": True, "url": self._ws_url(request)})
        if method == "auth.test":
            return web.json_response({
                "ok": True,
                "url": f"http://{request.host}/",
                "team": TEAM,
                "team_id": TEAM,
                "user": BOT_USER,
                "user_id": BOT_USER,
                "bot_id": BOT_ID,
            })
        if method == "users.info":
            user = params.get("user", USER)
            return web.json_response({"ok": True, "user": {"id": user, "name": user.lower(), "profile": {"display_name": "alice", "real_name": "Alice"}}})
        if method == "conversations.info":
            return web.json_response({"ok": True, "channel": {"id": params.get("channel", CHANNEL), "name": CHANNEL_NAME}})
        if method == "conversations.replies":
            channel = params.get("channel", CHANNEL)
            root = params.get("ts", "")
            messages = [
                m for m in self.channel_messages.get(channel, {}).values()
                if m.get("ts") == root or m.get("thread_ts") == root
            ]
            messages.sort(key=lambda m: m["ts"])
            return web.json_response({"ok": True, "messages": messages})
        if method == "chat.postMessage":
            ts = self._ts()
            message = {
                "type": "message",
                "user": BOT_USER,
                "bot_id": BOT_ID,
                "channel": params.get("channel"),
                "text": params.get("text", ""),
                "ts": ts,
            }
            if params.get("thread_ts"):
                message["thread_ts"] = params["thread_ts"]
            self.messages.append(message)
            self._record_message(message["channel"], message)
            return web.json_response({"ok": True, "ts": ts, "channel": message["channel"], "message": message})
        if method == "chat.postEphemeral":
            self.ephemeral.append(dict(params))
            return web.json_response({"ok": True, "message_ts": self._ts()})
        if method in ("reactions.add", "reactions.remove"):
            self.reactions.append({"method": method, **params})
            return web.json_response({"ok": True})
        if method == "views.open":
            view = params.get("view")
            if isinstance(view, str):
                view = json.loads(view)
            view = dict(view or {})
            view["id"] = "V" + secrets.token_hex(4)
            self.views_opened.append(view)
            return web.json_response({"ok": True, "view": view})
        if method == "files.info":
            self.files_info_calls.append(str(params.get("file") or ""))
            if params.get("file") != "FCONNECT":
                return web.json_response({"ok": False, "error": "file_not_found"})
            return web.json_response({"ok": True, "file": {
                "id": "FCONNECT",
                "name": "connect.png",
                "mimetype": "image/png",
                "size": 95,
                "url_private_download": f"http://{request.host}/files/pixel.png",
            }})
        if method == "files.getUploadURLExternal":
            file_id = "F" + secrets.token_hex(4)
            return web.json_response({
                "ok": True,
                "file_id": file_id,
                "upload_url": f"http://{request.host}/upload/{file_id}",
            })
        if method == "files.completeUploadExternal":
            files = params.get("files") or []
            if isinstance(files, str):
                files = json.loads(files)
            record = {"files": files, "channel": params.get("channel_id") or params.get("channel"), "thread_ts": params.get("thread_ts"), "initial_comment": params.get("initial_comment", "")}
            self.uploads.append(record)
            return web.json_response({"ok": True, "files": [{"id": f.get("id"), "title": f.get("title")} for f in files]})
        return web.json_response({"ok": False, "error": f"unknown_method_{method}"}, status=404)

    async def upload_file(self, request: web.Request) -> web.Response:
        # The real upload target accepts raw bytes. Keep only their length and a small hash-free marker.
        body = await request.read()
        self.uploads.append({"upload_target": request.match_info["file_id"], "bytes": len(body)})
        return web.Response(text="OK")

    async def download_file(self, request: web.Request) -> web.Response:
        if request.match_info["name"] != "pixel.png":
            return web.Response(status=404)
        import base64
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
        return web.Response(body=png, content_type="image/png")

    async def inject_message(
        self,
        text: str,
        *,
        user: str = USER,
        channel: str = CHANNEL,
        thread_ts: str | None = None,
        files: list[dict] | None = None,
        bot: bool = False,
        subtype: str | None = None,
    ) -> str:
        """Store and deliver one Slack message event; returns its ts."""
        ts = self._ts()
        event = {
            "type": "app_mention" if f"<@{BOT_USER}>" in text else "message",
            "user": user,
            "text": text,
            "ts": ts,
            "event_ts": ts,
            "channel": channel,
            "team": TEAM,
        }
        if subtype is not None:
            event["subtype"] = subtype
        if bot:
            event.pop("user", None)  # bot_message events commonly carry bot_id without user
            event["bot_id"] = "BDRIVER"
            event["subtype"] = "bot_message"
        if thread_ts is not None:
            event["thread_ts"] = thread_ts
        if files:
            event["files"] = files
            event["subtype"] = "file_share"
        stored = dict(event)
        self._record_message(channel, stored)
        await self._send_event(event)
        return ts

    async def _send_event(self, event: dict) -> None:
        envelope = {
            "envelope_id": "E" + secrets.token_hex(6),
            "type": "events_api",
            "accepts_response_payload": False,
            "payload": {
                "token": "verification-token",
                "team_id": TEAM,
                "api_app_id": "AAPP1",
                "type": "event_callback",
                "event_id": "Ev" + secrets.token_hex(4),
                "event_time": 1700000000,
                "event": event,
            },
        }
        await self._broadcast(envelope)

    async def inject_slash_command(self, command: str = "/mcp-add", *, channel: str = CHANNEL) -> str:
        trigger = "trigger-" + secrets.token_hex(4)
        await self._broadcast({
            "envelope_id": "E" + secrets.token_hex(6),
            "type": "slash_commands",
            "accepts_response_payload": True,
            "payload": {
                "token": "verification-token",
                "team_id": TEAM,
                "team_domain": "fake",
                "channel_id": channel,
                "channel_name": CHANNEL_NAME,
                "user_id": USER,
                "user_name": "alice",
                "command": command,
                "text": "",
                "api_app_id": "AAPP1",
                "is_enterprise_install": "false",
                "response_url": f"http://127.0.0.1:{self.port}/response/unused",
                "trigger_id": trigger,
            },
        })
        return trigger

    async def inject_view_submission(self, view: dict, values: dict[str, str]) -> None:
        state_values = {
            block: {"value": {"type": "plain_text_input", "value": value}}
            for block, value in values.items()
        }
        submitted = dict(view)
        submitted["state"] = {"values": state_values}
        await self._broadcast({
            "envelope_id": "E" + secrets.token_hex(6),
            "type": "interactive",
            "accepts_response_payload": False,
            "payload": {
                "type": "view_submission",
                "team": {"id": TEAM, "domain": "fake"},
                "user": {"id": USER, "name": "alice"},
                "api_app_id": "AAPP1",
                "token": "verification-token",
                "trigger_id": "trigger-submission",
                "view": submitted,
            },
        })

    async def _broadcast(self, payload: dict) -> None:
        if not self._sockets:
            raise RuntimeError("no Slack socket is connected")
        dead = []
        for ws in list(self._sockets):
            try:
                await ws.send_str(json.dumps(payload))
            except ConnectionError:
                dead.append(ws)
        for ws in dead:
            self._sockets.discard(ws)

    async def wait_message(self, contains: str, *, timeout: float = 10, thread_ts: str | None = None) -> dict:
        async def go():
            while True:
                for message in self.messages:
                    if contains in message.get("text", "") and (thread_ts is None or message.get("thread_ts") == thread_ts):
                        return message
                await asyncio.sleep(0.05)

        return await asyncio.wait_for(go(), timeout)

    async def wait_ephemeral(self, contains: str, *, timeout: float = 10) -> dict:
        async def go():
            while True:
                for message in self.ephemeral:
                    if contains in message.get("text", ""):
                        return message
                await asyncio.sleep(0.05)

        return await asyncio.wait_for(go(), timeout)
