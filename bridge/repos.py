"""Discord-free git helpers: one repository per channel, created empty or cloned from an https URL."""
import asyncio
import logging
import os
import re
import shutil
from pathlib import Path

from .config import PlatformId

log = logging.getLogger("bridge.repos")

CLONE_TIMEOUT = 600
GIT_TIMEOUT = 30
URL = re.compile(r"^https://[A-Za-z0-9._~/%+:-]+$")
SLUG_UNSAFE = re.compile(r"[^a-z0-9]+")


class RepoError(Exception):
    pass


def validate_url(url: str) -> str:
    """An https repository URL without credentials, spaces or shell characters."""
    if len(url) > 300 or not URL.match(url) or "@" in url:
        raise RepoError("The repository URL must be an https:// URL without credentials or spaces, for example https://github.com/owner/repo.git")
    return url


def folder_name(channel_name: str | None, channel_id: PlatformId) -> str:
    slug = SLUG_UNSAFE.sub("-", (channel_name or "").lower()).strip("-")[:30] or "channel"
    return f"{slug}-{channel_id}"


async def _git(*args: str, cwd: Path | None = None, timeout: int = GIT_TIMEOUT) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        proc = await asyncio.create_subprocess_exec(
            "git", *args, cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True,
        )
    except OSError as e:
        raise RepoError(f"cannot start git: {e.strerror}")
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RepoError(f"`git {args[0]}` timed out after {timeout}s")
    text = out.decode(errors="replace").strip()
    if proc.returncode != 0:
        raise RepoError(f"`git {args[0]}` failed: {text[-400:]}")
    return text


async def init_repo(path: Path) -> None:
    """A new empty repository on branch main (reused if one is already there)."""
    if (path / ".git").exists():
        return
    path.mkdir(parents=True, exist_ok=True)
    await _git("init", "-b", "main", cwd=path)


async def clone_repo(url: str, path: Path) -> None:
    """Clone into `path`, which must not hold a repository yet. A failed clone leaves nothing behind."""
    if (path / ".git").exists():
        raise RepoError("This channel already has a repository.")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        await _git("clone", "--", url, str(path), timeout=CLONE_TIMEOUT)
    except RepoError:
        shutil.rmtree(path, ignore_errors=True)
        raise


async def is_pristine(path: Path) -> bool:
    """True for a repository that was just created: no commits and no files besides .git."""
    try:
        await _git("rev-parse", "--verify", "-q", "HEAD", cwd=path)
        return False  # has a commit
    except RepoError:
        pass
    return not [p for p in path.iterdir() if p.name != ".git"]


async def describe(path: Path) -> str:
    """Remote, branch and last commit of the repository, for `!repo`."""
    try:
        remotes = await _git("remote", "-v", cwd=path)
        branch = await _git("symbolic-ref", "--short", "HEAD", cwd=path)
    except RepoError as e:
        return str(e)
    try:
        last = await _git("log", "-1", "--format=%h %s", cwd=path)
    except RepoError:
        last = "no commits yet"
    remote = remotes.splitlines()[0].split()[1] if remotes else "none"
    return f"Folder: `{path}`\nBranch: `{branch}`\nRemote: {remote}\nLast commit: {last}"
