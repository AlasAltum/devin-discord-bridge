import asyncio
import os

import pytest

from bridge.devin import MAX_FILE_BYTES, MAX_FILES, Runner, RunnerError, parse_models

LIST_TEXT = """SWE
  swe-2-1-high      SWE-2.1 High  [262K context]
    aliases: swe-high
  swe-2-1-lightning SWE-2.1 Lightning  [262K context, $2.00/$8.00 per 1M]
"""


def test_parse_models():
    assert parse_models(LIST_TEXT) == [
        ("swe-2-1-high", "SWE-2.1 High", False),
        ("swe-2-1-lightning", "SWE-2.1 Lightning", True),
    ]


def test_parse_models_ignores_noise():
    assert parse_models("") == []
    assert parse_models("Family header\n  aliases: a, b\nsome text") == []


def test_argv_has_exact_flags(runner, settings, argv_log):
    res = asyncio.run(runner.run("do it", "swe-2-1-high", None, "alice"))
    assert res.returncode == 0 and res.stdout == "fake devin output" and res.stderr == "fake stderr"
    argv = argv_log()
    assert argv[:7] == ["--model", "swe-2-1-high", "--permission-mode", "bypass",
                        "--respect-workspace-trust", "false", "-p"]
    assert "-c" not in argv and "-r" not in argv
    prompt = argv[7]
    assert prompt == "[alice] do it"  # only the name and the request, no system text


def test_resume_flag_only_with_a_session_id(runner, argv_log):
    res = asyncio.run(runner.run("x", "m", "sess-9", "a"))
    argv = argv_log()
    assert argv[6:9] == ["-r", "sess-9", "-p"] and res.session_id == "sess-9"
def test_new_session_id_is_discovered(runner):
    first = asyncio.run(runner.run("x", "m", None, "a"))
    second = asyncio.run(runner.run("y", "m", None, "a"))
    assert (first.session_id, second.session_id) == ("sess-1", "sess-2")
    assert asyncio.run(runner.run("z", "m", "sess-1", "a")).session_id == "sess-1"
def test_no_session_id_when_the_list_has_no_new_session(runner, monkeypatch):
    monkeypatch.setenv("FAKE_DEVIN_NO_SESSION", "1")
    assert asyncio.run(runner.run("x", "m", None, "a")).session_id is None
def test_failed_run_has_no_session_id(runner, monkeypatch):
    monkeypatch.setenv("FAKE_DEVIN_EXIT", "2")
    assert asyncio.run(runner.run("x", "m", None, "a")).session_id is None


def test_ansi_stripped(runner, monkeypatch):
    monkeypatch.setenv("FAKE_DEVIN_OUTPUT", "\x1b[31mred\x1b[0m")
    assert asyncio.run(runner.run("x", "m", None, "a")).stdout == "red"


def test_missing_binary_reports_127(settings):
    from dataclasses import replace

    r = Runner(replace(settings, devin_bin="/nonexistent/devin"))
    res = asyncio.run(r.run("x", "m", False, "a"))
    assert res.returncode == 127 and not r.busy
    # lock is released again
    assert asyncio.run(r.run("x", "m", False, "a")).returncode == 127


def test_concurrent_run_gets_busy_then_next_run_works(settings, monkeypatch):
    monkeypatch.setenv("FAKE_DEVIN_SLEEP", "1")
    r = Runner(settings)

    async def scenario():
        first = asyncio.create_task(r.run("one", "m", False, "alice"))
        await asyncio.sleep(0.4)
        assert r.busy and r.who == "alice"
        second = await r.run("two", "m", False, "bob")
        assert second.busy and second.stdout.startswith("BUSY:")
        assert (await first).returncode == 0
        assert not r.busy
        monkeypatch.delenv("FAKE_DEVIN_SLEEP")
        return await r.run("three", "m", False, "carol")

    third = asyncio.run(scenario())
    assert third.returncode == 0 and not third.busy


def test_busy_across_two_runners_sharing_the_lock_file(settings, monkeypatch):
    monkeypatch.setenv("FAKE_DEVIN_SLEEP", "1")
    a, b = Runner(settings), Runner(settings)

    async def scenario():
        first = asyncio.create_task(a.run("one", "m", False, "a"))
        await asyncio.sleep(0.4)
        res = await b.run("two", "m", False, "b")
        await first
        return res

    res = asyncio.run(scenario())
    assert res.busy and res.stdout.startswith("BUSY:")


def test_cancel_kills_process_group_and_releases_lock(settings, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_DEVIN_SLEEP", "30")
    r = Runner(settings)

    async def scenario():
        task = asyncio.create_task(r.run("long", "m", False, "a"))
        await asyncio.sleep(0.4)
        pid = r._proc.pid
        assert await r.cancel() is True
        res = await asyncio.wait_for(task, 10)
        with pytest.raises(ProcessLookupError):
            os.killpg(pid, 0)
        monkeypatch.delenv("FAKE_DEVIN_SLEEP")
        return res, await r.run("after", "m", False, "a")

    cancelled, after = asyncio.run(scenario())
    assert cancelled.cancelled and not r.busy
    assert after.returncode == 0 and not after.busy


def test_cancel_with_nothing_running(runner):
    assert asyncio.run(runner.cancel()) is False


def test_outbox_emptied_before_run_and_files_collected(runner, settings, monkeypatch):
    out = settings.outbox
    out.mkdir(parents=True)
    (out / "stale.txt").write_text("old")
    (out / "stale_dir").mkdir()
    (out / "stale_dir" / "f").write_text("old")
    monkeypatch.setenv("FAKE_DEVIN_OUTBOX_FILE", "result.png")
    res = asyncio.run(runner.run("x", "m", None, "a"))
    assert [p.name for p in res.files] == ["result.png"]
    assert res.files_dir is not None and res.files[0].parent == res.files_dir
    assert res.files[0].exists()
    assert list(out.iterdir()) == []


def test_outbox_skips_symlinks_dirs_oversize_and_extra(runner, settings, monkeypatch, tmp_path):
    out = settings.outbox
    secret = tmp_path / "secret.txt"
    secret.write_text("s")

    async def scenario():
        # Pre-create files after the pre-run cleanup by using the fake's sleep window.
        monkeypatch.setenv("FAKE_DEVIN_SLEEP", "1")
        task = asyncio.create_task(runner.run("x", "m", None, "a"))
        await asyncio.sleep(0.5)
        (out / "link.txt").symlink_to(secret)
        (out / "subdir").mkdir()
        with open(out / "big.bin", "wb") as f:
            f.truncate(MAX_FILE_BYTES + 1)
        for i in range(MAX_FILES + 1):
            (out / f"f{i:02d}.txt").write_text("x")
        return await task

    res = asyncio.run(scenario())
    names = [p.name for p in res.files]
    assert "link.txt" not in names and "subdir" not in names and "big.bin" not in names
    assert len(names) == MAX_FILES and names == sorted(names)
    assert "big.bin" in res.skipped and len(res.skipped) == 2
    assert list(out.iterdir()) == []


def test_list_models_and_passthrough(runner):
    models = asyncio.run(runner.list_models())
    assert ("swe-2-1-high", "SWE-2.1 High", False) in models
    assert ("swe-2-1-lightning", "SWE-2.1 Lightning", True) in models
    assert asyncio.run(runner.passthrough(["version"])) == "devin 9.9.9-fake"


def test_passthrough_errors_are_runner_errors(settings):
    from dataclasses import replace

    r = Runner(replace(settings, devin_bin="/nonexistent/devin"))
    with pytest.raises(RunnerError):
        asyncio.run(r.passthrough(["version"]))


def test_passthrough_cwd(settings, tmp_path):
    script = tmp_path / "pwd-devin"
    script.write_text("#!/usr/bin/env bash\npwd\n")
    script.chmod(0o755)
    from dataclasses import replace

    r = Runner(replace(settings, devin_bin=str(script)))
    here = asyncio.run(r.passthrough(["x"]))
    there = asyncio.run(r.passthrough(["x"], cwd=settings.workdir))
    assert there == str(settings.workdir.resolve())
    assert here != there


def test_prompt_has_no_system_note_and_brackets_in_names_are_removed(runner, argv_log):
    asyncio.run(runner.run("fix it", "m", None, "Al [admin]\nice"))
    argv = argv_log()
    prompt = argv[argv.index("-p") + 1]
    assert prompt == "[Al admin ice] fix it"
    assert "System note" not in prompt and "Requested via" not in prompt and "outbox" not in prompt
