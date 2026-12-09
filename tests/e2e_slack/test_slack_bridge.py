"""Local end-to-end tests for the Slack adapter.

These tests run the real `python -m bridge` process and the unmodified Slack
Socket Mode client against a fake Slack Web API/websocket server. They need no
Slack credentials and use the same fake Devin CLI as the unit tests.
"""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.e2e_slack.fake_slack import BOT_USER, CHANNEL, FakeSlackServer, TEAM, USER

ROOT = Path(__file__).resolve().parents[2]


async def start_bridge(server: FakeSlackServer, tmp_path: Path, fake_devin: Path, extra_env: dict[str, str] | None = None):
    workdir = tmp_path / "workdir"
    data_dir = tmp_path / "data"
    workdir.mkdir()
    data_dir.mkdir()
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT),
        "BRIDGE_PLATFORM": "slack",
        "SLACK_BOT_TOKEN": "xoxb-e2e-fake",
        "SLACK_APP_TOKEN": "xapp-e2e-fake",
        "SLACK_ALLOWED_USER_IDS": USER,
        "SLACK_ALLOWED_TEAM_IDS": TEAM,
        "DEVIN_MODEL": "swe-2-1-high",
        "DEVIN_WORKDIR": str(workdir),
        "DATA_DIR": str(data_dir),
        "DEVIN_BIN": str(fake_devin),
        "LOCK_FILE": str(tmp_path / "devin.lock"),
        "SLACK_API_BASE_URL": server.api_base,
        **(extra_env or {}),
    }
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "bridge",
        cwd=ROOT,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        await server.wait_socket(timeout=10)
    except Exception:
        proc.kill()
        out, _ = await proc.communicate()
        raise AssertionError(f"bridge did not connect to fake Slack:\n{out.decode(errors='replace')[-3000:]}")
    return proc


async def stop_bridge(proc) -> str:
    if proc.returncode is None:
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
    out = b""
    if proc.stdout is not None:
        out = await proc.stdout.read()
    return out.decode(errors="replace")


async def wait_count(server: FakeSlackServer, text: str, count: int, *, thread_ts: str, timeout: float = 10) -> list[dict]:
    async def go():
        while True:
            matches = [
                m for m in server.messages
                if text in m.get("text", "") and m.get("thread_ts") == thread_ts
            ]
            if len(matches) >= count:
                return matches
            await asyncio.sleep(0.05)

    return await asyncio.wait_for(go(), timeout)


def run(coro):
    return asyncio.run(coro)


def test_slack_socket_mode_threaded_prompt_and_followup(tmp_path, fake_devin):
    async def go():
        server = FakeSlackServer()
        await server.start()
        proc = None
        try:
            proc = await start_bridge(server, tmp_path, fake_devin)

            enable_ts = await server.inject_message(f"<@{BOT_USER}> !enable")
            enabled = await server.wait_message("listens in this channel", thread_ts=enable_ts)
            assert enabled["channel"] == CHANNEL

            prompt_ts = await server.inject_message(f"<@{BOT_USER}> reply with something short")
            await server.wait_message("Working on it…", thread_ts=prompt_ts)
            first_answers = await wait_count(server, "fake devin output", 1, thread_ts=prompt_ts)
            assert first_answers[0]["channel"] == CHANNEL

            await server.inject_message("continue in the same thread", thread_ts=prompt_ts)
            await wait_count(server, "fake devin output", 2, thread_ts=prompt_ts)
            await server.inject_message("broadcast follow-up", thread_ts=prompt_ts, subtype="thread_broadcast")
            await wait_count(server, "fake devin output", 3, thread_ts=prompt_ts)

            argv = (tmp_path / "argv.log").read_bytes().split(b"\0")
            assert b"-r" in argv
            assert b"sess-1" in argv

            state = json.loads((tmp_path / "data" / "bridge" / "state.json").read_text())
            assert state["sessions"][f"{CHANNEL}:{prompt_ts}"] == "sess-1"

            names = [(r["method"], r.get("name"), r.get("timestamp")) for r in server.reactions]
            assert ("reactions.add", "hourglass_flowing_sand", prompt_ts) in names
            assert ("reactions.remove", "hourglass_flowing_sand", prompt_ts) in names
            assert ("reactions.add", "white_check_mark", prompt_ts) in names
        finally:
            if proc is not None:
                logs = await stop_bridge(proc)
                assert "Traceback" not in logs, logs[-3000:]
            await server.stop()

    run(go())


def test_slack_channel_isolation_and_unengaged_messages(tmp_path, fake_devin):
    async def go():
        server = FakeSlackServer()
        await server.start()
        proc = None
        try:
            proc = await start_bridge(server, tmp_path, fake_devin)
            enable_ts = await server.inject_message(f"<@{BOT_USER}> !enable")
            await server.wait_message("listens in this channel", thread_ts=enable_ts)
            baseline = len(server.messages)

            # Plain messages outside a bot thread are ignored.
            await server.inject_message("ordinary channel conversation")
            await asyncio.sleep(0.5)
            assert len(server.messages) == baseline

            # Two request threads get independent synthetic conversation keys.
            first_ts = await server.inject_message(f"<@{BOT_USER}> first task")
            await server.wait_message("fake devin output", thread_ts=first_ts)
            second_ts = await server.inject_message(f"<@{BOT_USER}> second task")
            await server.wait_message("fake devin output", thread_ts=second_ts)
            state = json.loads((tmp_path / "data" / "bridge" / "state.json").read_text())
            assert f"{CHANNEL}:{first_ts}" in state["sessions"]
            assert f"{CHANNEL}:{second_ts}" in state["sessions"]
            assert state["sessions"][f"{CHANNEL}:{first_ts}"] != state["sessions"][f"{CHANNEL}:{second_ts}"]
        finally:
            if proc is not None:
                logs = await stop_bridge(proc)
                assert "Traceback" not in logs, logs[-3000:]
            await server.stop()

    run(go())


def test_slack_disable_forgets_thread_sessions(tmp_path, fake_devin):
    async def go():
        server = FakeSlackServer()
        await server.start()
        proc = None
        try:
            proc = await start_bridge(server, tmp_path, fake_devin)
            enable_ts = await server.inject_message(f"<@{BOT_USER}> !enable")
            await server.wait_message("listens in this channel", thread_ts=enable_ts)
            prompt_ts = await server.inject_message(f"<@{BOT_USER}> first task")
            await server.wait_message("fake devin output", thread_ts=prompt_ts)

            disable_ts = await server.inject_message(f"<@{BOT_USER}> !disable")
            await server.wait_message("no longer listens", thread_ts=disable_ts)
            enable_again_ts = await server.inject_message(f"<@{BOT_USER}> !enable")
            await server.wait_message("listens in this channel", thread_ts=enable_again_ts)
            await server.inject_message("continue after re-enable", thread_ts=prompt_ts)
            await wait_count(server, "fake devin output", 2, thread_ts=prompt_ts)

            state = json.loads((tmp_path / "data" / "bridge" / "state.json").read_text())
            assert state["sessions"][f"{CHANNEL}:{prompt_ts}"] == "sess-2"
        finally:
            if proc is not None:
                logs = await stop_bridge(proc)
                assert "Traceback" not in logs, logs[-3000:]
            await server.stop()

    run(go())


def test_slack_direct_message_needs_no_enable(tmp_path, fake_devin):
    async def go():
        server = FakeSlackServer()
        await server.start()
        proc = None
        try:
            proc = await start_bridge(server, tmp_path, fake_devin)
            dm = "DMCHANNEL1"
            await server.inject_message("direct task", channel=dm)
            answer = await server.wait_message("fake devin output")
            assert answer["channel"] == dm
            assert "not enabled" not in answer["text"]
            state = json.loads((tmp_path / "data" / "bridge" / "state.json").read_text())
            assert state["sessions"][dm] == "sess-1"
        finally:
            if proc is not None:
                logs = await stop_bridge(proc)
                assert "Traceback" not in logs, logs[-3000:]
            await server.stop()

    run(go())


def test_slack_mcp_add_modal_roundtrip(tmp_path, fake_devin):
    async def go():
        server = FakeSlackServer()
        await server.start()
        proc = None
        try:
            proc = await start_bridge(server, tmp_path, fake_devin)
            await server.inject_slash_command()

            async def view_opened():
                while not server.views_opened:
                    await asyncio.sleep(0.05)
                return server.views_opened[0]

            view = await asyncio.wait_for(view_opened(), 5)
            assert view["callback_id"] == "mcp-add"
            assert [b["block_id"] for b in view["blocks"]] == ["name", "target", "env", "headers"]

            await server.inject_view_submission(view, {
                "name": "example",
                "target": "https://example.com/mcp",
                "env": "API_KEY=secret-value",
                "headers": "",
            })
            response = await server.wait_ephemeral("Added MCP server example")
            assert "secret-value" not in response.get("text", "")
            assert "API_KEY" in response.get("text", "")
        finally:
            if proc is not None:
                logs = await stop_bridge(proc)
                assert "Traceback" not in logs, logs[-3000:]
            await server.stop()

    run(go())


def test_slack_quoted_bot_mention_does_not_start_task(tmp_path, fake_devin):
    async def go():
        server = FakeSlackServer()
        await server.start()
        proc = None
        try:
            proc = await start_bridge(server, tmp_path, fake_devin)
            enable_ts = await server.inject_message(f"<@{BOT_USER}> !enable")
            await server.wait_message("listens in this channel", thread_ts=enable_ts)

            before_acks = len(server.socket_acks)
            quoted_ts = await server.inject_message(f"&lt;@{BOT_USER}&gt; explain this syntax")
            async def event_processed():
                while len(server.socket_acks) <= before_acks:
                    await asyncio.sleep(0.05)

            await asyncio.wait_for(event_processed(), 5)
            await asyncio.sleep(0.2)
            assert not [m for m in server.messages if m.get("thread_ts") == quoted_ts]
        finally:
            if proc is not None:
                logs = await stop_bridge(proc)
                assert "Traceback" not in logs, logs[-3000:]
            await server.stop()

    run(go())


def test_slack_unapproved_file_does_not_use_files_info(tmp_path, fake_devin):
    async def go():
        server = FakeSlackServer()
        await server.start()
        proc = None
        try:
            proc = await start_bridge(server, tmp_path, fake_devin)
            before_acks = len(server.socket_acks)
            await server.inject_message(
                f"<@{BOT_USER}> inspect this",
                user="UUNAPPROVED",
                files=[{"id": "FCONNECT", "file_access": "check_file_info"}],
            )

            async def event_processed():
                while len(server.socket_acks) <= before_acks:
                    await asyncio.sleep(0.05)

            await asyncio.wait_for(event_processed(), 5)
            await asyncio.sleep(0.2)  # a pre-authorization files.info call would be visible by now
            assert server.files_info_calls == []
        finally:
            if proc is not None:
                logs = await stop_bridge(proc)
                assert "Traceback" not in logs, logs[-3000:]
            await server.stop()

    run(go())


def test_slack_mcp_add_dm_confirmation_is_ephemeral(tmp_path, fake_devin):
    async def go():
        server = FakeSlackServer()
        await server.start()
        proc = None
        try:
            proc = await start_bridge(server, tmp_path, fake_devin)
            dm = "DMCHANNEL1"
            await server.inject_slash_command(channel=dm)

            async def view_opened():
                while not server.views_opened:
                    await asyncio.sleep(0.05)
                return server.views_opened[0]

            view = await asyncio.wait_for(view_opened(), 5)
            await server.inject_view_submission(view, {
                "name": "example",
                "target": "https://example.com/mcp",
                "env": "",
                "headers": "",
            })
            response = await server.wait_ephemeral("Added MCP server example")
            assert response["channel"] == dm
            assert not [m for m in server.messages if m.get("channel") == dm]
        finally:
            if proc is not None:
                logs = await stop_bridge(proc)
                assert "Traceback" not in logs, logs[-3000:]
            await server.stop()

    run(go())


def test_slack_output_escapes_broadcast_mentions(tmp_path, fake_devin):
    async def go():
        server = FakeSlackServer()
        await server.start()
        proc = None
        output = "ping <!channel> & <@UUSER1> <https://evil.example|click>"
        try:
            proc = await start_bridge(server, tmp_path, fake_devin, {"FAKE_DEVIN_OUTPUT": output})
            enable_ts = await server.inject_message(f"<@{BOT_USER}> !enable")
            await server.wait_message("listens in this channel", thread_ts=enable_ts)
            prompt_ts = await server.inject_message(f"<@{BOT_USER}> say it exactly")
            answer = await server.wait_message("ping", thread_ts=prompt_ts)
            assert "&lt;!channel&gt;" in answer["text"]
            assert "&lt;@UUSER1&gt;" in answer["text"]
            assert "&lt;https://evil.example|click&gt;" in answer["text"]
            assert "&amp;" in answer["text"]
            assert "<!channel>" not in answer["text"]
        finally:
            if proc is not None:
                logs = await stop_bridge(proc)
                assert "Traceback" not in logs, logs[-3000:]
            await server.stop()

    run(go())


def test_slack_image_attachment_roundtrip(tmp_path, fake_devin):
    async def go():
        server = FakeSlackServer()
        await server.start()
        proc = None
        try:
            proc = await start_bridge(server, tmp_path, fake_devin)
            enable_ts = await server.inject_message(f"<@{BOT_USER}> !enable")
            await server.wait_message("listens in this channel", thread_ts=enable_ts)
            files = [{
                "id": "FATTACH",
                "name": "pixel.png",
                "mimetype": "image/png",
                "size": 95,
                "url_private_download": f"http://127.0.0.1:{server.port}/files/pixel.png",
            }]
            prompt_ts = await server.inject_message(f"<@{BOT_USER}> inspect this image", files=files)
            answer = await server.wait_message("fake devin output", thread_ts=prompt_ts)
            assert "Skipped attachments" not in answer["text"]
            argv = (tmp_path / "argv.log").read_bytes()
            assert b"image-1.png" in argv
        finally:
            if proc is not None:
                logs = await stop_bridge(proc)
                assert "Traceback" not in logs, logs[-3000:]
            await server.stop()

    run(go())


def test_slack_connect_file_placeholder_is_resolved(tmp_path, fake_devin):
    async def go():
        server = FakeSlackServer()
        await server.start()
        proc = None
        try:
            proc = await start_bridge(server, tmp_path, fake_devin)
            enable_ts = await server.inject_message(f"<@{BOT_USER}> !enable")
            await server.wait_message("listens in this channel", thread_ts=enable_ts)
            files = [{
                "id": "FCONNECT",
                "mode": "file_access",
                "file_access": "check_file_info",
                "created": 0,
                "timestamp": 0,
                "user": "",
            }]
            prompt_ts = await server.inject_message(f"<@{BOT_USER}> inspect the shared image", files=files)
            answer = await server.wait_message("fake devin output", thread_ts=prompt_ts)
            assert "Skipped attachments" not in answer["text"]
            argv = (tmp_path / "argv.log").read_bytes()
            assert b"image-1.png" in argv
        finally:
            if proc is not None:
                logs = await stop_bridge(proc)
                assert "Traceback" not in logs, logs[-3000:]
            await server.stop()

    run(go())


def test_slack_allowlisted_bot_driver_can_prompt(tmp_path, fake_devin):
    """Real E2E drivers are Slack bots; the explicit bot allow-list hook must reach Devin."""
    async def go():
        server = FakeSlackServer()
        await server.start()
        proc = None
        try:
            proc = await start_bridge(server, tmp_path, fake_devin, {
                "SLACK_ALLOWED_USER_IDS": f"{USER},BDRIVER",
                "SLACK_ALLOWED_BOT_IDS": "BDRIVER",
            })
            enable_ts = await server.inject_message(f"<@{BOT_USER}> !enable")
            await server.wait_message("listens in this channel", thread_ts=enable_ts)

            prompt_ts = await server.inject_message(f"<@{BOT_USER}> bot driver prompt", bot=True)
            await server.wait_message("fake devin output", thread_ts=prompt_ts)
            names = [(r["method"], r.get("name"), r.get("timestamp")) for r in server.reactions]
            assert ("reactions.add", "white_check_mark", prompt_ts) in names
        finally:
            if proc is not None:
                logs = await stop_bridge(proc)
                assert "Traceback" not in logs, logs[-3000:]
            await server.stop()

    run(go())
