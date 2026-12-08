"""E2E against the real Discord gateway. Skipped unless the E2E environment is set.

Run through scripts/e2e-discord.sh, never in the normal unit-test suite:
it needs real bot tokens and spends real Devin credits on the prompt tests.
"""
import asyncio
import base64
import os

import pytest

from tests.e2e.driver import Driver

REQUIRED = ("E2E_DRIVER_TOKEN", "E2E_CHANNEL_ID", "E2E_BRIDGE_ID")
missing = [name for name in REQUIRED if not os.environ.get(name)]
pytestmark = pytest.mark.skipif(bool(missing), reason=f"e2e environment not set ({', '.join(missing)})")

PROMPT_TIMEOUT = float(os.environ.get("E2E_PROMPT_TIMEOUT", "420"))
PNG_1PX = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


def run(coro):
    return asyncio.run(coro)


def make_driver():
    return Driver(os.environ["E2E_DRIVER_TOKEN"], int(os.environ["E2E_CHANNEL_ID"]), int(os.environ["E2E_BRIDGE_ID"]))


@pytest.fixture(scope="session")
def enabled_channel():
    """Enable the channel once for the whole run; the state persists in the bridge container."""
    async def go():
        d = make_driver()
        try:
            mid = await d.post(f"<@{d.bridge_id}> !enable")
            reply = await d.wait_reply(mid, timeout=60)
            assert "listens in this channel" in reply["content"], reply["content"]
        finally:
            await d.close()
    run(go())


def test_unmentioned_message_is_ignored(enabled_channel):
    async def go():
        d = make_driver()
        try:
            mid = await d.post("hello without a mention")
            await d.wait_no_reply(mid, seconds=8)
        finally:
            await d.close()
    run(go())


def test_status_after_enable(enabled_channel):
    async def go():
        d = make_driver()
        try:
            mid = await d.post(f"<@{d.bridge_id}> !status")
            reply = await d.wait_reply(mid, timeout=30)
            assert "Busy:" in reply["content"] and "Model:" in reply["content"]
        finally:
            await d.close()
    run(go())


def test_repo_command(enabled_channel):
    async def go():
        d = make_driver()
        try:
            mid = await d.post(f"<@{d.bridge_id}> !repo")
            reply = await d.wait_reply(mid, timeout=30)
            assert "Branch:" in reply["content"]
        finally:
            await d.close()
    run(go())


def test_prompt_roundtrip_with_real_devin(enabled_channel):
    async def go():
        d = make_driver()
        try:
            mid = await d.post(f"<@{d.bridge_id}> Reply with the exact word READY and nothing else.")
            reply = await d.wait_reply(mid, timeout=PROMPT_TIMEOUT, poll=5)
            assert "READY" in reply["content"]
        finally:
            await d.close()
    run(go())


def test_image_attachment_reaches_devin(enabled_channel):
    async def go():
        d = make_driver()
        try:
            mid = await d.post(
                f"<@{d.bridge_id}> I attached an image. Reply listing the absolute file path(s) of the attached image(s) and nothing else.",
                attachment=("pixel.png", PNG_1PX, "image/png"),
            )
            reply = await d.wait_reply(mid, timeout=PROMPT_TIMEOUT, poll=5)
            assert ".png" in reply["content"], reply["content"]
            assert "Skipped attachments" not in reply["content"]
        finally:
            await d.close()
    run(go())
