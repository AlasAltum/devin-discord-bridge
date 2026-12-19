"""Platform-independent message handling: access checks, `!` commands, Devin prompts."""

import asyncio
import json
import logging
import os
import re
import shutil
import time
import uuid
from collections import deque
from urllib.parse import parse_qsl, urlsplit
from dataclasses import dataclass
from pathlib import Path

from . import repos
from .config import Settings, State
from .devin import Runner, RunnerError
from .images import prompt_with_images, save_images
from .mcp import McpInputError, parse_form, parse_text
from .shell import ShellRunner
from .text import command_rest, parse_command, scrub

log = logging.getLogger("bridge.handler")

INLINE_LIMIT = 2000  # Discord's message limit; kept for Slack too, so answers behave the same on both platforms
MAX_MESSAGES = 5  # text pieces sent as separate messages before the rest goes into answer.md
MAX_ATTACHMENTS = 10  # Discord's limit per message; Slack files are uploaded one by one
MAX_QUEUE = 20
SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]*$")

HELP = """In a server or workspace channel, start your message with an @mention of the bot. In a direct message no mention is needed.
Messages that are not commands are sent to Devin as a task. Each channel has its own Devin session.
`!enable [repo-url]` listen in this channel with its own repository: a new empty one, or a clone of the https URL (the bot ignores channels until you do this)
`!git-clone <url>` download a GitHub repository into this channel and work on it (enables the channel)
`!repo` show this channel's repository
`!disable` stop listening in this channel
`!channels` list the enabled channels
`!help` this list
`!model` show the current model
`!model <slug>` switch model (kept across restarts)
`!models [filter]` list models, PAID ones are marked
`!new` start a fresh Devin session in this channel
`!status` show whether Devin is busy, the model and this channel's session
`!doctor` run `devin doctor`
`!version` run `devin version`
`!cancel` stop the running task
`!queue <prompt>` run the prompt after the current task (also `!queue` to list and `!queue clear`)
`!mcp list|get|add-http|add-stdio|remove|enable|disable` manage MCP servers (no secrets here)
`/mcp-add` slash command: opens a private form to add an MCP server that needs secrets"""
SECRET_ENV_NAMES = ("DISCORD_BOT_TOKEN", "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "DEVIN_CREDENTIAL", "GITHUB_TOKEN", "GH_TOKEN")
ENV_DUMP = re.compile(r"(^|[\s;&|(])(env|printenv)(\s|$|[;&|)])|/proc/\S*/environ")
SHELL_ENV_WARNING = (
    "Warning: dumping environment variables with !shell is not recommended. "
    "Exact values of known secrets (platform tokens, Devin credential, GitHub token) are masked as ***, "
    "but encoding, splitting or transforming them defeats the mask. Use !shell only in private channels."
)
HELP_SHELL = "\n`!shell <command>` run a shell command in the workdir (independent of Devin)"


@dataclass
class Ctx:
    """Where a message came from."""
    channel_id: str
    parent_id: str | None = None
    guild_id: str | None = None
    name: str | None = None


@dataclass
class Queued:
    author_id: str
    name: str
    prompt: str
    reply: object
    channel_id: str
    workdir: Path
    preview: str = ""
    inbox: Path | None = None


def _split(text: str, limit: int, max_pieces: int) -> tuple[list[str], str]:
    """Up to max_pieces pieces of at most `limit` characters, split at newlines when possible.
    The second return value is what did not fit (empty when everything did)."""
    pieces = []
    while len(text) > limit and len(pieces) < max_pieces:
        cut = text.rfind("\n", limit // 2, limit)
        if cut == -1:
            piece, text = text[:limit], text[limit:]
        else:
            piece, text = text[:cut], text[cut + 1:]
        pieces.append(piece)
    if len(text) <= limit and (text or not pieces):
        pieces.append(text)
        text = ""
    return pieces, text


class Handler:
    def __init__(self, settings: Settings, state: State, runner: Runner):
        self.settings = settings
        self.state = state
        self.runner = runner
        self.shell = ShellRunner(settings)
        self._queue: deque[Queued] = deque()
        self._worker: asyncio.Task | None = None
        self.presence = None  # optional async callable(busy: bool, queued: int), set by adapters that support presence
        runner.on_busy_change = self._refresh_presence

    def _safe_reply(self, reply, extra_secrets=()):
        """Reply wrapper masking exact container secret values before text reaches the channel."""
        secrets = [*self._secret_values(), *extra_secrets]

        async def safe(text: str, files=None):
            await reply(scrub(text, secrets), files)

        return safe

    def is_allowed(self, author_id, guild_id, channel_id) -> bool:
        author_id = str(author_id)
        guild_id = str(guild_id) if guild_id is not None else None
        channel_id = str(channel_id)
        s = self.settings
        if author_id not in s.allowed_user_ids:
            log.info("ignored message from user %s (not allowed)", author_id)
            return False
        if guild_id is not None:
            if s.allowed_guild_ids and guild_id not in s.allowed_guild_ids:
                log.info("ignored message: server %s is not in the allow-list", guild_id)
                return False
            if s.allowed_channel_ids and channel_id not in s.allowed_channel_ids:
                log.info("ignored message: channel %s is not in the allow-list", channel_id)
                return False
        return True
    async def handle(self, author_id, guild_id, channel_id, author_is_bot, display_name, text, reply, attachments=(), mentioned=False, parent_id=None, channel_name=None):
        """One chat message. `text` has the bot mention removed. Server channels need `mentioned`;
        direct messages (no guild/workspace) do not. `parent_id` is the channel of a thread."""
        author_id = str(author_id)
        channel_id = str(channel_id)
        parent_id = str(parent_id) if parent_id is not None else None
        guild_id = str(guild_id) if guild_id is not None else None
        reply = self._safe_reply(reply)
        if author_is_bot and author_id not in self.settings.allowed_bot_ids:
            return
        if not self.is_allowed(author_id, guild_id, parent_id or channel_id):
            return
        if guild_id is not None and not mentioned:
            return
        if not text.strip() and not attachments:
            return
        command = parse_command(text) if text.strip() else None
        ctx = Ctx(channel_id, parent_id, guild_id, channel_name)
        if guild_id is not None and not self._listening(channel_id, parent_id):
            if command is not None and command[0] == "enable":
                await self._cmd_enable(command[1], reply, ctx)
            elif command is not None and command[0] == "git-clone":
                await self._cmd_git_clone(command[1], reply, ctx)
            else:
                log.info("message in channel %s, which is not enabled", channel_id)
                await reply("This channel is not enabled. Mention the bot with `!enable` here to make it listen in this channel.")
            return
        if command is None:
            workdir = await self._workdir(ctx)
            await self._prompt(author_id, display_name, text.strip(), reply, list(attachments), channel_id, workdir)
            return
        name, args = command
        log.info("command %s from user %s", name, author_id)
        if name == "queue":
            await self._cmd_queue(command_rest(text), reply, ctx, author_id, display_name, list(attachments))
        elif name == "shell":
            await self._cmd_shell(command_rest(text), reply, ctx)
        elif name == "git-clone":
            await self._cmd_git_clone(args, reply, ctx)
        elif name in ("enable", "disable", "new", "status", "repo"):
            await getattr(self, f"_cmd_{name}")(args, reply, ctx)
        elif name == "mcp":
            await self._cmd_mcp(command_rest(text), reply)
        else:
            await getattr(self, f"_cmd_{name}")(args, reply)
    async def _say(self, reply, text: str):
        await self._send(reply, text)

    def _scrubbed_file(self, path: Path, scratch) -> Path:
        """Return a copy of an outbound file with exact container secret values masked."""
        data = path.read_bytes()
        clean = data
        for secret in self._secret_values():
            if secret:
                clean = clean.replace(secret.encode(), b"***")
        if clean == data:
            return path
        folder = scratch()
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / path.name
        target.write_bytes(clean)
        return target

    async def _send(self, reply, text: str, files=()):
        """Send text and files. Text goes out as messages of at most 2000 characters, split at
        newlines when possible. After MAX_MESSAGES pieces the rest is attached as answer.md."""
        text = scrub(text, self._secret_values())
        folder = None

        def scratch() -> Path:
            nonlocal folder
            if folder is None:
                folder = self.settings.data_dir / "replies" / uuid.uuid4().hex
                folder.mkdir(parents=True, exist_ok=True)
            return folder / "files"

        files = [self._scrubbed_file(path, scratch) for path in files]
        pieces, rest = _split(text, INLINE_LIMIT, MAX_MESSAGES)
        full = None
        if rest:
            if folder is None:
                folder = self.settings.data_dir / "replies" / uuid.uuid4().hex
                folder.mkdir(parents=True, exist_ok=True)
            full = folder / "answer.md"
            full.write_text(rest)
        try:
            first, *more = pieces
            await reply(first, files[:MAX_ATTACHMENTS] or None)
            files = files[MAX_ATTACHMENTS:]
            while files:
                await reply("(more files)", files[:MAX_ATTACHMENTS])
                files = files[MAX_ATTACHMENTS:]
            for piece in more:
                await reply(piece)
            if full is not None:
                await reply("[... the answer continues in the attached answer.md]", [full])
        finally:
            if folder is not None:
                shutil.rmtree(folder, ignore_errors=True)

    def _listening(self, channel_id, parent_id) -> bool:
        enabled = self.state.enabled_channels
        return channel_id in enabled or (parent_id is not None and parent_id in enabled)

    def _owner(self, ctx: Ctx) -> str:
        """The enabled channel whose repository this message uses (a thread uses its parent's)."""
        enabled = self.state.enabled_channels
        if ctx.channel_id in enabled or ctx.parent_id is None or ctx.parent_id not in enabled:
            return ctx.channel_id
        return ctx.parent_id

    async def _workdir(self, ctx: Ctx) -> Path:
        """The repository folder for this message. Direct messages use the default repository;
        each server channel has its own, created empty the first time it is needed."""
        if ctx.guild_id is None:
            return self.settings.workdir
        owner = self._owner(ctx)
        rel = self.state.repos.get(owner) or repos.folder_name(ctx.name if owner == ctx.channel_id else None, owner)
        path = self.settings.channels_dir / rel
        try:
            await repos.init_repo(path)
        except repos.RepoError as e:
            log.error("repository setup failed: %s", type(e).__name__)
            raise
        if self.state.repos.get(owner) != rel:
            self.state.repos[owner] = rel
            self.state.save()
        return path

    async def _prompt(self, author_id, display_name, prompt, reply, attachments, channel_id, workdir):
        """Save image attachments (if any), run Devin, and always delete the saved files."""
        inbox = None
        if attachments:
            inbox = self.settings.inbox / uuid.uuid4().hex
            paths, notes = await save_images(attachments, inbox)
            if notes:
                await reply("Skipped attachments: " + "; ".join(notes))
            if paths:
                prompt = prompt_with_images(prompt, paths)
            elif not prompt:
                return
        try:
            await self._run_prompt(author_id, display_name, prompt, reply, channel_id, workdir)
        finally:
            if inbox is not None:
                shutil.rmtree(inbox, ignore_errors=True)

    async def _run_prompt(self, author_id, display_name, prompt, reply, channel_id, workdir, queued=False) -> bool:
        """Run one prompt and answer. Returns True when Devin was busy and nothing was answered
        (only for `queued` prompts, which retry later); a busy plain prompt gets a BUSY reply."""
        log.info("prompt of %d chars from user %s", len(prompt), author_id)
        st = self.state
        result = await self.runner.run(prompt, st.model, st.sessions.get(channel_id), display_name, workdir)
        if result.busy:
            if queued:
                return True
            await reply(result.stdout + " Or queue it with `!queue <your prompt>`.")
            return False
        if result.cancelled:
            await reply("Cancelled.")
            return False
        if result.returncode != 0:
            msg = f"Devin exited with code {result.returncode}"
            if result.stderr:
                msg += "\n" + result.stderr[-1500:]
            await reply(msg)
            return False
        if result.session_id:
            st.sessions[channel_id] = result.session_id
            st.save()
        body = result.stdout or "(no output)"
        if result.skipped:
            body += "\n\nNot attached (over 8 MiB or more than 10 files): " + ", ".join(result.skipped)
        await self._send(reply, body, result.files)
        return False

    async def _refresh_presence(self) -> None:
        if self.presence is None:
            return
        busy = self.runner.busy or bool(self._queue) or self._worker is not None
        try:
            await self.presence(busy, len(self._queue))
        except Exception as e:  # a status update must never break a task
            log.warning("presence update failed: %s", type(e).__name__)

    async def wait_idle(self) -> None:
        """Wait until the queue is empty and nothing from it is running (used by tests)."""
        while self._worker is not None:
            await asyncio.wait([self._worker])

    def _discard(self, item: Queued) -> None:
        if item.inbox is not None:
            shutil.rmtree(item.inbox, ignore_errors=True)

    async def _cmd_queue(self, rest, reply, ctx, author_id, display_name, attachments):
        rest = rest.strip()
        if rest.lower() == "clear":
            count = len(self._queue)
            while self._queue:
                self._discard(self._queue.popleft())
            await reply(f"Cleared {count} queued prompt(s)." if count else "The queue is empty.")
            await self._refresh_presence()
            return
        if not rest and not attachments:
            if not self._queue:
                await reply("The queue is empty. Use `!queue <prompt>` to add a prompt that runs after the current task.")
                return
            lines = [f"{i}. {q.name}: {q.preview}" for i, q in enumerate(self._queue, 1)]
            await self._say(reply, "Queued prompts:\n" + "\n".join(lines) + "\n`!queue clear` removes them.")
            return
        if len(self._queue) >= MAX_QUEUE:
            await reply(f"The queue is full ({MAX_QUEUE} prompts). Wait for it to shrink or use `!queue clear`.")
            return
        prompt, inbox, preview = rest, None, " ".join(rest.split())[:60] or "(image)"
        if attachments:
            inbox = self.settings.inbox / uuid.uuid4().hex
            paths, notes = await save_images(attachments, inbox)
            if notes:
                await reply("Skipped attachments: " + "; ".join(notes))
            if paths:
                prompt = prompt_with_images(rest, paths)
            elif not rest:
                return
        ahead = len(self._queue) + (1 if self.runner.busy or self._worker is not None else 0)
        self._queue.append(Queued(author_id, display_name, prompt, reply, ctx.channel_id, await self._workdir(ctx), preview, inbox))
        log.info("queued prompt of %d chars from user %s (%d ahead)", len(prompt), author_id, ahead)
        if ahead:
            await reply(f"Queued. {ahead} task(s) run before it. I will answer here when it runs.")
        if self._worker is None:
            self._worker = asyncio.get_running_loop().create_task(self._drain())
        await self._refresh_presence()

    async def _drain(self) -> None:
        """Run queued prompts one after the other, retrying while another task holds the Devin lock."""
        try:
            while self._queue:
                item = self._queue.popleft()
                try:
                    busy = await self._run_prompt(item.author_id, item.name, item.prompt, item.reply, item.channel_id, item.workdir, queued=True)
                except Exception as e:  # one failing prompt must not stop the queue
                    log.error("queued prompt failed: %s", type(e).__name__)
                    busy = False
                if busy:
                    self._queue.appendleft(item)
                    await asyncio.sleep(2)
                else:
                    self._discard(item)
        finally:
            self._worker = None
            await self._refresh_presence()

    async def _cmd_help(self, args, reply):
        await reply(HELP + (HELP_SHELL if self.settings.enable_shell_command else ""))

    async def _cmd_model(self, args, reply):
        st = self.state
        if not args:
            await reply(f"Current model: `{st.model}` (default from config: `{self.settings.default_model}`)")
            return
        slug = args[0].lower()
        if not SLUG.match(slug):
            await reply("Invalid model name. Use `!models` to see valid slugs.")
            return
        try:
            models = await self.runner.list_models()
        except RunnerError as e:
            await reply(f"Cannot check the model list, model unchanged: {e}")
            return
        found = {m[0]: m for m in models}
        if slug not in found:
            await reply(f"Unknown model `{slug}`. Use `!models` to see valid slugs.")
            return
        st.model = slug
        st.save()
        msg = f"Model set to `{slug}`."
        if found[slug][2]:
            msg += " Warning: this model is PAID."
        await reply(msg)

    async def _cmd_models(self, args, reply):
        try:
            models = await self.runner.list_models()
        except RunnerError as e:
            await reply(f"Cannot list models: {e}")
            return
        needle = " ".join(args).lower()
        lines = [
            f"`{slug}` {label}{' PAID' if paid else ''}"
            for slug, label, paid in models
            if needle in slug.lower() or needle in label.lower()
        ]
        await self._say(reply, "\n".join(lines) or "No models match.")

    async def _cmd_new(self, args, reply, ctx):
        channel_id = ctx.channel_id
        if self.runner.busy:
            await reply("BUSY: cannot start a new session while a task is running. Use `!cancel` first.")
            return
        self.state.sessions.pop(channel_id, None)
        self.state.save()
        await reply("The next task in this channel starts a fresh session.")

    async def _cmd_enable(self, args, reply, ctx):
        """Listen in this channel. `!enable` makes a new empty repository for it, `!enable <url>` clones one."""
        key = ctx.channel_id
        rel = self.state.repos.get(key) or repos.folder_name(ctx.name, key)
        path = self.settings.channels_dir / rel
        existing = (path / ".git").exists()
        try:
            if args:
                url = repos.validate_url(args[0])
                if existing:
                    await reply("This channel already has a repository, so the URL was not cloned. Use `!repo` to see it, or remove it first.")
                else:
                    await reply("Cloning the repository...")
                    await repos.clone_repo(url, path)
            else:
                await repos.init_repo(path)
        except repos.RepoError as e:
            await reply(f"Could not set up the repository: {e}")
            return
        self.state.repos[key] = rel
        self.state.enabled_channels.add(key)
        self.state.save()
        how = "an existing repository" if existing else ("a clone" if args else "a new empty repository")
        await reply(f"The bot now listens in this channel, with {how} in `{rel}` and its own Devin session. Mention it with `@bot` to ask for something. Use `!disable` to stop.")

    async def _cmd_git_clone(self, args, reply, ctx):
        """Download a repository into this channel's folder and work on it. The channel is enabled too.
        A channel that already holds work keeps it: use a new channel for another project."""
        if ctx.guild_id is None:
            await reply("Direct messages use the default repository. Run `!git-clone` in a server channel.")
            return
        if len(args) != 1:
            await reply("Usage: `!git-clone <https-repo-url>` (for example `!git-clone https://github.com/owner/repo.git`)")
            return
        key = ctx.channel_id
        rel = self.state.repos.get(key) or repos.folder_name(ctx.name, key)
        path = self.settings.channels_dir / rel
        try:
            url = repos.validate_url(args[0])
            if (path / ".git").exists():
                if not await repos.is_pristine(path):
                    await reply("This channel already has a repository with work in it (see `!repo`). Use a new channel for another project, or remove this folder with `!shell rm -rf` first.")
                    return
                shutil.rmtree(path)  # an empty repository from `!enable`, replaced by the clone
            await reply("Cloning the repository...")
            await repos.clone_repo(url, path)
        except repos.RepoError as e:
            await reply(f"Could not clone the repository: {e}")
            return
        self.state.repos[key] = rel
        self.state.enabled_channels.add(key)
        self.state.sessions.pop(key, None)  # a new project starts with a fresh session
        self.state.save()
        await self._say(reply, f"Cloned into `{rel}`. The bot listens in this channel and works in that repository with a fresh Devin session.\n" + await repos.describe(path))

    async def _cmd_disable(self, args, reply, ctx):
        self.state.enabled_channels.discard(ctx.channel_id)
        self.state.sessions.pop(ctx.channel_id, None)
        self.state.save()
        await reply("The bot no longer listens in this channel and its Devin session was forgotten. The repository folder is kept, `!enable` uses it again.")

    async def _cmd_repo(self, args, reply, ctx):
        await self._say(reply, await repos.describe(await self._workdir(ctx)))

    async def _cmd_channels(self, args, reply):
        ids = sorted(self.state.enabled_channels)
        refs = [f"<#{i.split(':', 1)[0]}>" for i in ids]
        await reply("Enabled channels: " + (", ".join(refs) if ids else "none. Use `@bot !enable` in a channel."))

    async def _cmd_status(self, args, reply, ctx):
        channel_id = ctx.channel_id
        r, st = self.runner, self.state
        if r.busy:
            busy = f"yes, started {int(time.monotonic() - r.started_at)}s ago by {r.who}"
        else:
            busy = "no"
        await reply(
            f"Busy: {busy}\n"
            f"Queued prompts: {len(self._queue)}\n"
            f"Repository: `{self.state.repos.get(self._owner(ctx), 'default')}`\n"
            f"Model: `{st.model}`\n"
            f"Session in this channel: {'`' + st.sessions[channel_id] + '`' if channel_id in st.sessions else 'none yet, the next task starts one'}\n"
            f"Workdir: `{await self._workdir(ctx)}`"
        )

    async def _passthrough(self, args, reply):
        try:
            out = await self.runner.passthrough(args)
        except RunnerError as e:
            await reply(str(e)[:1900])
            return
        await self._say(reply, out or "(no output)")

    async def _cmd_doctor(self, args, reply):
        await self._passthrough(["doctor"], reply)

    async def _cmd_version(self, args, reply):
        await self._passthrough(["version"], reply)

    async def _cmd_cancel(self, args, reply):
        devin_stopped = await self.runner.cancel()
        shell_stopped = await self.shell.cancel()
        if not (devin_stopped or shell_stopped):
            await reply("Nothing is running.")

    async def _cmd_shell(self, rest, reply, ctx):
        s = self.settings
        if not s.enable_shell_command:
            await reply("The !shell command is disabled on this bot (ENABLE_SHELL_COMMAND=false).")
            return
        if not rest:
            await reply("Usage: !shell <command>")
            return
        if ENV_DUMP.search(rest):
            await reply(SHELL_ENV_WARNING)
        result = await self.shell.run(rest, await self._workdir(ctx))
        if result.busy:
            await reply("BUSY: a shell command is already running. Wait for it or use `!cancel`.")
            return
        await self._say(reply, scrub(result.output, self._secret_values()) or "(no output)")
        if result.cancelled:
            await reply("Cancelled.")
        elif result.timed_out:
            await reply(f"[timed out after {s.shell_timeout}s]")
        elif result.returncode != 0:
            await reply(f"[exit code {result.returncode}]")
        if result.truncated:
            await reply(f"[output truncated at {s.shell_max_output} bytes]")
    def _mcp_secret_values(self) -> list[str]:
        """Secret values stored in Devin's user MCP config, or [] when it is unreadable."""
        home = os.environ.get("HOME")
        if not home:
            return []
        try:
            data = json.loads((Path(home) / ".config" / "devin" / "mcp_config.json").read_text())
        except (OSError, ValueError):
            return []
        values = []
        servers = data.get("mcpServers", {}) if isinstance(data, dict) else {}
        if not isinstance(servers, dict):
            return []
        for server in servers.values():
            if not isinstance(server, dict):
                continue
            for field in ("env", "headers"):
                mapping = server.get(field)
                if isinstance(mapping, dict):
                    for value in mapping.values():
                        if not isinstance(value, str):
                            continue
                        values.append(value)
                        if field == "headers" and len(value.split()) > 1:
                            values.append(value.split()[-1])  # the credential part of `Scheme credential`
            url = server.get("url")
            if isinstance(url, str):
                try:
                    parts = urlsplit(url)
                    if parts.query:
                        values.append(parts.query)
                        values.extend(v for _, v in parse_qsl(parts.query, keep_blank_values=True) if v)
                    if parts.password:
                        values.append(parts.password)
                except ValueError:
                    pass
        return values

    def _secret_values(self) -> list[str]:
        """Secrets of this container, masked in text and file output."""
        values = [os.environ.get(n, "") for n in SECRET_ENV_NAMES]
        all_values = [*values, *self.settings.token_values, *self._mcp_secret_values()]
        return [v for v in all_values if len(v) >= 4]
    async def _cmd_mcp(self, rest, reply):
        try:
            argv = parse_text(rest)
        except McpInputError as e:
            await reply(str(e))
            return
        try:
            out = await self.runner.passthrough(argv, cwd=self.settings.workdir)
        except RunnerError as e:
            await reply(str(e)[:1900])
            return
        await self._say(reply, out or "(no output)")
    async def mcp_add_form(self, author_id, guild_id, channel_id, name, target, env_text, headers_text, reply):
        raw_reply = reply
        reply = self._safe_reply(raw_reply)
        if not self.is_allowed(author_id, guild_id, channel_id):
            await reply("You are not allowed to use this bot.")
            return
        try:
            form = parse_form(name, target, env_text, headers_text)
        except McpInputError as e:
            await reply(str(e))
            return
        reply = self._safe_reply(raw_reply, form.secrets)
        name = name.strip()
        log.info("mcp-add of server %s from user %s", name, author_id)
        try:
            await self.runner.passthrough(form.argv, cwd=self.settings.workdir)
        except RunnerError as e:
            await reply(scrub(f"Could not add MCP server {name}: {e}", form.secrets)[:1900])
            return
        await reply(
            f"Added MCP server {name} (user scope). "
            f"Env: {', '.join(form.env_keys) or 'none'}. Headers: {', '.join(form.header_names) or 'none'}. "
            "Applies to the next task."
        )
