import asyncio
import os
from dataclasses import replace

import pytest

from bridge.shell import ShellRunner


@pytest.fixture
def shell(settings):
    return ShellRunner(replace(settings, shell_timeout=1, shell_max_output=100))


def test_output_and_exit_code(shell):
    res = asyncio.run(shell.run("echo hi; exit 3"))
    assert res.output == "hi" and res.returncode == 3
    assert not (res.timed_out or res.truncated or res.cancelled or res.busy)


def test_runs_in_workdir_and_merges_stderr(settings):
    res = asyncio.run(ShellRunner(settings).run("pwd; echo oops >&2"))
    assert res.output.splitlines() == [str(settings.workdir.resolve()), "oops"]


def test_output_cap_keeps_draining(shell):
    res = asyncio.run(asyncio.wait_for(shell.run("head -c 10000 /dev/zero | tr '\\0' x; echo done >&2"), 10))
    assert res.truncated and res.output == "x" * 100
    assert res.returncode == 0


def test_timeout_kills_process_group(shell):
    async def scenario():
        started = asyncio.get_running_loop().time()
        res = await shell.run("sleep 30 & echo $! > pid; sleep 30")
        return res, asyncio.get_running_loop().time() - started

    res, elapsed = asyncio.run(scenario())
    assert res.timed_out and elapsed < 4 and not shell.busy
    pid = int((shell.settings.workdir / "pid").read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_concurrent_second_call_is_busy(shell):
    async def scenario():
        first = asyncio.create_task(shell.run("sleep 0.5; echo first"))
        await asyncio.sleep(0.1)
        second = await shell.run("echo second")
        return await first, second

    first, second = asyncio.run(scenario())
    assert second.busy and first.output == "first" and not shell.busy


def test_cancel_kills_running_command(settings):
    shell = ShellRunner(replace(settings, shell_timeout=60))

    async def scenario():
        task = asyncio.create_task(shell.run("sleep 30"))
        await asyncio.sleep(0.3)
        pid = shell._proc.pid
        assert await shell.cancel() is True
        res = await asyncio.wait_for(task, 10)
        with pytest.raises(ProcessLookupError):
            os.killpg(pid, 0)
        return res

    res = asyncio.run(scenario())
    assert res.cancelled and not res.timed_out and not shell.busy


def test_cancel_with_nothing_running(shell):
    assert asyncio.run(shell.cancel()) is False


def test_command_not_logged(shell, caplog):
    import logging
    with caplog.at_level(logging.DEBUG):
        asyncio.run(shell.run("echo TOP-SECRET-COMMAND-TEXT >/dev/null"))
    assert "TOP-SECRET-COMMAND-TEXT" not in caplog.text
