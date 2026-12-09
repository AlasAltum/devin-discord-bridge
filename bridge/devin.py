"""Runs the Devin CLI: single-run lock, cancel, outbox files, model list."""

import asyncio
import fcntl
import json
import logging
import os
import re
import shutil
import signal
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .config import Settings
from .text import strip_ansi

log = logging.getLogger("bridge.devin")

MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_FILES = 10
PASSTHROUGH_TIMEOUT = 30

_MODEL_LINE = re.compile(r"^\s+(\S+)\s+(.*?)\s*\[([^\]]*)\]\s*$")


class RunnerError(Exception):
    pass


@dataclass
class RunResult:
    returncode: int | None = None
    stdout: str = ""
    stderr: str = ""
    cancelled: bool = False
    busy: bool = False
    files: list[Path] = field(default_factory=list)
    files_dir: Path | None = None  # per-run staging directory the handler removes after sending
    skipped: list[str] = field(default_factory=list)
    session_id: str | None = None  # Devin session the run used or created


def parse_models(text: str) -> list[tuple[str, str, bool]]:
    """Return (slug, label, paid) for each model line of `devin models list`."""
    models = []
    for line in strip_ansi(text).splitlines():
        if line.strip().startswith("aliases:"):
            continue
        m = _MODEL_LINE.match(line)
        if m:
            models.append((m.group(1), m.group(2), "$" in m.group(3)))
    return models


class Runner:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.who = ""
        self.started_at = 0.0
        self._busy = False
        self._proc: asyncio.subprocess.Process | None = None
        self._cancel_requested = False
        self.on_busy_change = None  # optional async callable, called when a run starts or ends

    async def _notify(self) -> None:
        if self.on_busy_change is not None:
            try:
                await self.on_busy_change()
            except Exception as e:  # a status update must never break a run
                log.warning("busy hook failed: %s", type(e).__name__)

    @property
    def busy(self) -> bool:
        return self._busy

    async def run(self, prompt: str, model: str, session_id: str | None, who: str, workdir: Path | None = None) -> RunResult:
        s = self.settings
        workdir = workdir or s.workdir
        fd = os.open(s.lock_file, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            detail = ""
            if self._busy:
                detail = f" (started {int(time.monotonic() - self.started_at)}s ago by {self.who})"
            return RunResult(
                busy=True,
                stdout=f"BUSY: Devin is running another task{detail}. Try again when it finishes.",
            )

        proc = None
        try:
            self._busy = True
            self.who = " ".join(who.replace("[", "").replace("]", "").split())
            self.started_at = time.monotonic()
            self._cancel_requested = False
            await self._notify()
            files: list[Path] = []
            files_dir: Path | None = None
            skipped: list[str] = []

            _empty_dir(s.outbox)
            known = await self._session_activity(workdir) if session_id is None else {}
            full_prompt = f"[{self.who}] {prompt}"
            argv = [
                s.devin_bin, "--model", model,
                "--permission-mode", "bypass",
                "--respect-workspace-trust", "false",
                *(["-r", session_id] if session_id else []),
                "-p", full_prompt,
            ]
            try:
                proc = await asyncio.create_subprocess_exec(
                    *argv,
                    cwd=workdir,
                    start_new_session=True,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except OSError as e:
                return RunResult(returncode=127, stderr=f"cannot start {s.devin_bin}: {e.strerror}")
            self._proc = proc
            out, err = await proc.communicate()
            if not self._cancel_requested:
                files, skipped = _collect_outbox(s.outbox)
                if files:
                    # Move the files while the run lock is still held. The next task may
                    # empty the shared outbox before this answer has finished uploading.
                    files_dir = s.data_dir / "replies" / uuid.uuid4().hex
                    files_dir.mkdir(parents=True, exist_ok=True)
                    staged = []
                    for path in files:
                        target = files_dir / path.name
                        shutil.move(str(path), target)
                        staged.append(target)
                    files = staged
                _empty_dir(s.outbox)
            log.info("devin exited with code %s", proc.returncode)
            if session_id is None and proc.returncode == 0 and not self._cancel_requested:
                session_id = await self._new_session(known, workdir)
            return RunResult(
                session_id=session_id,
                returncode=proc.returncode,
                stdout=strip_ansi(out.decode(errors="replace")).strip(),
                stderr=strip_ansi(err.decode(errors="replace")).strip(),
                cancelled=self._cancel_requested,
                files=files,
                files_dir=files_dir,
                skipped=skipped,
            )
        finally:
            if proc is not None and proc.returncode is None:
                _killpg(proc, signal.SIGKILL)
            self._proc = None
            self._busy = False
            os.close(fd)  # closing the descriptor releases the flock
            await self._notify()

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

    async def passthrough(self, args: list[str], *, cwd: Path | None = None) -> str:
        """Run `devin <args>` and return its combined output."""
        try:
            proc = await asyncio.create_subprocess_exec(
                self.settings.devin_bin, *args,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                cwd=cwd,
                start_new_session=True,
            )
        except OSError as e:
            raise RunnerError(f"cannot start {self.settings.devin_bin}: {e.strerror}")
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), PASSTHROUGH_TIMEOUT)
        except asyncio.TimeoutError:
            _killpg(proc, signal.SIGKILL)
            await proc.wait()
            raise RunnerError(f"`devin {' '.join(args)}` timed out after {PASSTHROUGH_TIMEOUT}s")
        text = strip_ansi(out.decode(errors="replace")).strip()
        if proc.returncode != 0:
            raise RunnerError(f"`devin {' '.join(args)}` exited with code {proc.returncode}: {text[-500:]}")
        return text

    async def _session_activity(self, workdir: Path) -> dict[str, float]:
        """Session ID -> last activity of the sessions in the workdir, `{}` if the list fails."""
        try:
            data = json.loads(await self.passthrough(["list", "--format", "json"], cwd=workdir))
            return {str(d["id"]): float(d.get("last_activity_at") or 0) for d in data}
        except (RunnerError, ValueError, KeyError, TypeError):
            log.warning("could not list Devin sessions")
            return {}

    async def _new_session(self, known: dict[str, float], workdir: Path) -> str | None:
        """The session that appeared since `known` was taken (the most recent one if several)."""
        now = await self._session_activity(workdir)
        new = [k for k in now if k not in known]
        if not new:
            log.warning("no new Devin session found after the run")
            return None
        return max(new, key=lambda k: now[k])

    async def list_models(self) -> list[tuple[str, str, bool]]:
        return parse_models(await self.passthrough(["models", "list"]))


def _killpg(proc: asyncio.subprocess.Process, sig: int) -> None:
    try:
        os.killpg(proc.pid, sig)
    except ProcessLookupError:
        pass


def _empty_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    for entry in path.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            entry.unlink(missing_ok=True)


def _collect_outbox(path: Path) -> tuple[list[Path], list[str]]:
    files, skipped = [], []
    for entry in sorted(path.iterdir(), key=lambda p: p.name):
        if entry.is_symlink() or not entry.is_file():
            continue
        if entry.stat().st_size > MAX_FILE_BYTES or len(files) >= MAX_FILES:
            skipped.append(entry.name)
        else:
            files.append(entry)
    return files, skipped
