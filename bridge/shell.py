"""Runs `!shell` commands with bash: own single-flight guard, timeout, output cap, cancel."""
import asyncio
import logging
import signal
from dataclasses import dataclass

from .config import Settings
from .devin import _killpg
from .text import strip_ansi

log = logging.getLogger("bridge.shell")


@dataclass
class ShellResult:
    output: str = ""
    returncode: int | None = None
    timed_out: bool = False
    truncated: bool = False
    cancelled: bool = False
    busy: bool = False


class ShellRunner:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._busy = False
        self._proc: asyncio.subprocess.Process | None = None
        self._cancel_requested = False

    @property
    def busy(self) -> bool:
        return self._busy

    async def run(self, command: str, cwd=None) -> ShellResult:
        if self._busy:
            return ShellResult(busy=True)
        self._busy = True  # set before the first await: two calls cannot both start
        self._cancel_requested = False
        s = self.settings
        proc = None
        try:
            try:
                proc = await asyncio.create_subprocess_exec(
                    "bash", "-c", command,
                    cwd=cwd or s.workdir,
                    start_new_session=True,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                )
            except OSError as e:
                return ShellResult(output=f"cannot start bash: {e.strerror}", returncode=127)
            self._proc = proc
            kept = bytearray()
            total = 0

            async def drain():
                nonlocal total
                while chunk := await proc.stdout.read(65536):
                    total += len(chunk)
                    room = s.shell_max_output - len(kept)
                    if room > 0:
                        kept.extend(chunk[:room])  # the rest is read and discarded
                await proc.wait()

            timed_out = False
            try:
                await asyncio.wait_for(drain(), s.shell_timeout)
            except asyncio.TimeoutError:
                timed_out = True
                _killpg(proc, signal.SIGKILL)
                await proc.wait()
            log.info("shell command of %d chars exited with code %s", len(command), proc.returncode)
            return ShellResult(
                output=strip_ansi(kept.decode(errors="replace")).strip(),
                returncode=proc.returncode,
                timed_out=timed_out,
                truncated=total > s.shell_max_output,
                cancelled=self._cancel_requested,
            )
        finally:
            if proc is not None and proc.returncode is None:
                _killpg(proc, signal.SIGKILL)
            self._proc = None
            self._busy = False

    async def cancel(self) -> bool:
        proc = self._proc
        if proc is None or proc.returncode is not None:
            return False
        self._cancel_requested = True
        _killpg(proc, signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except asyncio.TimeoutError:
            _killpg(proc, signal.SIGKILL)
            await proc.wait()
        return True
