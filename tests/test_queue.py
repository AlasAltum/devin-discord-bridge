import asyncio
from tests.test_handler import Replies

G = 7


def run(coro):
    return asyncio.run(coro)


def test_queue_runs_prompts_in_order_after_the_current_task(make_handler, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_DEVIN_SLEEP", "0.6")
    h = make_handler()
    seen = []
    async def scenario():
        first, second, third = Replies(), Replies(), Replies()
        t = asyncio.create_task(h.handle(1, None, 100, False, "alice", "first task", first))
        await asyncio.sleep(0.3)
        await h.handle(1, None, 100, False, "bob", "!queue second task", second)
        await h.handle(1, None, 100, False, "carol", "!queue third task", third)
        # while Devin is busy a plain prompt is refused and points to !queue
        refused = Replies()
        await h.handle(1, None, 100, False, "dave", "plain", refused)
        await t
        await h.wait_idle()
        return first, second, third, refused
    first, second, third, refused = run(scenario())
    assert first.texts == ["fake devin output"]
    assert second.texts[0].startswith("Queued. 1 task(s) run before it.")
    assert third.texts[0].startswith("Queued. 2 task(s) run before it.")
    assert second.texts[1] == "fake devin output" and third.texts[1] == "fake devin output"
    assert refused.texts[0].startswith("BUSY:") and "!queue" in refused.texts[0]
    assert h._queue == type(h._queue)() and h._worker is None


def test_queue_when_idle_runs_right_away_without_an_ack(make_handler, argv_log):
    h = make_handler()
    async def scenario():
        r = Replies()
        await h.handle(1, None, 100, False, "alice", "!queue do it", r)
        await h.wait_idle()
        return r
    r = run(scenario())
    assert r.texts == ["fake devin output"]
    argv = argv_log()
    assert "do it" in argv[argv.index("-p") + 1]


def test_queued_prompt_uses_its_own_channel_session(make_handler, monkeypatch, argv_log):
    monkeypatch.setenv("FAKE_DEVIN_SLEEP", "0.5")
    h = make_handler()
    async def scenario():
        a, b = Replies(), Replies()
        t = asyncio.create_task(h.handle(1, None, 100, False, "alice", "in a", a))
        await asyncio.sleep(0.25)
        await h.handle(1, None, 200, False, "alice", "!queue in b", b)
        await t
        await h.wait_idle()
    run(scenario())
    assert h.state.sessions == {"100": "sess-1", "200": "sess-2"}


def test_queue_list_and_clear(make_handler, monkeypatch):
    monkeypatch.setenv("FAKE_DEVIN_SLEEP", "0.8")
    h = make_handler()
    async def scenario():
        t = asyncio.create_task(h.handle(1, None, 100, False, "alice", "slow", Replies()))
        await asyncio.sleep(0.3)
        await h.handle(1, None, 100, False, "bob", "!queue write the report", Replies())
        listing, cleared, empty = Replies(), Replies(), Replies()
        await h.handle(1, None, 100, False, "bob", "!queue", listing)
        await h.handle(1, None, 100, False, "bob", "!queue clear", cleared)
        await h.handle(1, None, 100, False, "bob", "!queue", empty)
        await t
        await h.wait_idle()
        return listing, cleared, empty
    listing, cleared, empty = run(scenario())
    assert "1. bob: write the report" in listing.joined
    assert cleared.texts == ["Cleared 1 queued prompt(s)."]
    assert "queue is empty" in empty.joined


def test_queue_is_limited(settings, make_handler, monkeypatch):
    monkeypatch.setenv("FAKE_DEVIN_SLEEP", "0.6")
    h = make_handler()
    from bridge.handler import MAX_QUEUE
    async def scenario():
        t = asyncio.create_task(h.handle(1, None, 100, False, "alice", "slow", Replies()))
        await asyncio.sleep(0.3)
        for i in range(MAX_QUEUE):
            await h.handle(1, None, 100, False, "bob", f"!queue p{i}", Replies())
        full = Replies()
        await h.handle(1, None, 100, False, "bob", "!queue one too many", full)
        await h.handle(1, None, 100, False, "bob", "!queue clear", Replies())
        await t
        await h.wait_idle()
        return full
    assert "queue is full" in run(scenario()).joined


def test_unlisted_user_cannot_queue(make_handler):
    h = make_handler()
    async def scenario():
        r = Replies()
        await h.handle(2, None, 100, False, "eve", "!queue hack", r)
        return r
    r = run(scenario())
    assert r.items == [] and len(h._queue) == 0 and h._worker is None


def test_queue_needs_an_enabled_channel_in_a_server(make_handler):
    h = make_handler()
    async def scenario():
        r = Replies()
        await h.handle(1, G, 100, False, "alice", "!queue task", r, mentioned=True)
        return r
    r = run(scenario())
    assert "not enabled" in r.joined and len(h._queue) == 0


def test_status_shows_queue_length(make_handler):
    h = make_handler()
    async def scenario():
        r = Replies()
        await h.handle(1, None, 100, False, "alice", "!status", r)
        return r
    assert "Queued prompts: 0" in run(scenario()).joined


def test_presence_follows_busy_and_free(make_handler, monkeypatch):
    monkeypatch.setenv("FAKE_DEVIN_SLEEP", "0.4")
    h = make_handler()
    events = []
    async def presence(busy, queued):
        events.append((busy, queued))
    h.presence = presence
    async def scenario():
        t = asyncio.create_task(h.handle(1, None, 100, False, "alice", "slow", Replies()))
        await asyncio.sleep(0.2)
        await h.handle(1, None, 100, False, "bob", "!queue next", Replies())
        await t
        await h.wait_idle()
    run(scenario())
    assert events[0] == (True, 0)
    assert (True, 1) in events          # one prompt waiting
    assert events[-1] == (False, 0)      # free again at the end


def test_presence_hook_errors_never_break_a_task(make_handler):
    h = make_handler()
    async def broken(busy, queued):
        raise RuntimeError("discord is down")
    h.presence = broken
    async def scenario():
        r = Replies()
        await h.handle(1, None, 100, False, "alice", "work", r)
        return r
    assert run(scenario()).texts == ["fake devin output"]


def test_queued_images_are_saved_now_and_removed_after_the_run(settings, make_handler, monkeypatch):
    from tests.test_images import incoming, png
    monkeypatch.setenv("FAKE_DEVIN_SLEEP", "0.5")
    h = make_handler()
    async def scenario():
        t = asyncio.create_task(h.handle(1, None, 100, False, "alice", "slow", Replies()))
        await asyncio.sleep(0.25)
        r = Replies()
        await h.handle(1, None, 100, False, "bob", "!queue look at this", r, [incoming(png())])
        saved_while_waiting = list(settings.inbox.glob("*/image-1.png"))
        await t
        await h.wait_idle()
        return saved_while_waiting
    saved = run(scenario())
    assert len(saved) == 1
    assert list(settings.inbox.glob("*/*")) == []
