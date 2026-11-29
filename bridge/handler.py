"""Discord-free message handling: access checks, `!` commands, Devin prompts."""

import logging
import os
import re
import shutil
import time
import uuid

from .config import Settings, State
from .devin import Runner, RunnerError
from .images import prompt_with_images, save_images
from .mcp import McpInputError, parse_form, parse_text
from .shell import ShellRunner
from .text import chunk_text, command_rest, parse_command, scrub

log = logging.getLogger("bridge.handler")

SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]*$")

HELP = """In a server channel, start your message with an @mention of the bot. In a direct message no mention is needed.
Messages that are not commands are sent to Devin as a task. Each channel has its own Devin session.
`!enable` listen in this channel (the bot ignores channels until you do this)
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
`!mcp list|get|add-http|add-stdio|remove|enable|disable` manage MCP servers (no secrets here)
`/mcp-add` slash command: opens a private form to add an MCP server that needs secrets"""
SECRET_ENV_NAMES = ("DISCORD_BOT_TOKEN", "DEVIN_CREDENTIAL", "GITHUB_TOKEN", "GH_TOKEN")
ENV_DUMP = re.compile(r"(^|[\s;&|(])(env|printenv)(\s|$|[;&|)])|/proc/\S*/environ")
SHELL_ENV_WARNING = (
    "Warning: dumping environment variables with !shell is not recommended. "
    "Known secrets (Discord token, Devin credential, GitHub token) are masked as ***, "
    "but other variables are shown as they are. Use !shell only in private channels."
)
HELP_SHELL = "\n`!shell <command>` run a shell command in the workdir (independent of Devin)"


class Handler:
    def __init__(self, settings: Settings, state: State, runner: Runner):
        self.settings = settings
        self.state = state
        self.runner = runner
        self.shell = ShellRunner(settings)

    def is_allowed(self, author_id, guild_id, channel_id) -> bool:
        s = self.settings
        if author_id not in s.allowed_user_ids:
            log.info("ignored message from user %s (not allowed)", author_id)
            return False
        if guild_id is not None:
            if s.allowed_guild_ids and guild_id not in s.allowed_guild_ids:
                return False
            if s.allowed_channel_ids and channel_id not in s.allowed_channel_ids:
                return False
        return True
    async def handle(self, author_id, guild_id, channel_id, author_is_bot, display_name, text, reply, attachments=(), mentioned=False, parent_id=None):
        """One Discord message. `text` has the bot mention removed. Server channels need `mentioned`;
        direct messages (no guild) do not. `parent_id` is the channel of a thread."""
        if author_is_bot:
            return
        if not self.is_allowed(author_id, guild_id, channel_id):
            return
        if guild_id is not None and not mentioned:
            return
        if not text.strip() and not attachments:
            return
        command = parse_command(text) if text.strip() else None
        if guild_id is not None and not self._listening(channel_id, parent_id):
            if command is not None and command[0] == "enable":
                await self._cmd_enable([], reply, channel_id)
            else:
                await reply("This channel is not enabled. Send `@bot !enable` here to make the bot listen in it.")
            return
        if command is None:
            await self._prompt(author_id, display_name, text.strip(), reply, list(attachments), channel_id)
            return
        name, args = command
        log.info("command %s from user %s", name, author_id)
        if name in ("enable", "disable", "new", "status"):
            await getattr(self, f"_cmd_{name}")(args, reply, channel_id)
        elif name in ("shell", "mcp"):
            await getattr(self, f"_cmd_{name}")(command_rest(text), reply)
        else:
            await getattr(self, f"_cmd_{name}")(args, reply)

    async def _say(self, reply, text: str):
        for chunk in chunk_text(text):
            await reply(chunk)

    def _listening(self, channel_id, parent_id) -> bool:
        enabled = self.state.enabled_channels
        return channel_id in enabled or (parent_id is not None and parent_id in enabled)

    async def _prompt(self, author_id, display_name, prompt, reply, attachments, channel_id):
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
            await self._run_prompt(author_id, display_name, prompt, reply, channel_id)
        finally:
            if inbox is not None:
                shutil.rmtree(inbox, ignore_errors=True)

    async def _run_prompt(self, author_id, display_name, prompt, reply, channel_id):
        log.info("prompt of %d chars from user %s", len(prompt), author_id)
        st = self.state
        result = await self.runner.run(prompt, st.model, st.sessions.get(channel_id), display_name)
        if result.busy:
            await reply(result.stdout)
            return
        if result.cancelled:
            await reply("Cancelled.")
            return
        if result.returncode != 0:
            msg = f"Devin exited with code {result.returncode}"
            if result.stderr:
                msg += "\n" + result.stderr[-1500:]
            await reply(msg)
            return
        if result.session_id:
            st.sessions[channel_id] = result.session_id
            st.save()
        body = result.stdout or "(no output)"
        if result.skipped:
            body += "\n\nNot attached (over 8 MiB or more than 10 files): " + ", ".join(result.skipped)
        chunks = chunk_text(body)
        for i, chunk in enumerate(chunks):
            last = i == len(chunks) - 1
            await reply(chunk, result.files if last and result.files else None)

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

    async def _cmd_new(self, args, reply, channel_id):
        if self.runner.busy:
            await reply("BUSY: cannot start a new session while a task is running. Use `!cancel` first.")
            return
        self.state.sessions.pop(channel_id, None)
        self.state.save()
        await reply("The next task in this channel starts a fresh session.")

    async def _cmd_enable(self, args, reply, channel_id):
        self.state.enabled_channels.add(channel_id)
        self.state.save()
        await reply("The bot now listens in this channel. Mention it with `@bot` to ask for something. Use `!disable` to stop.")

    async def _cmd_disable(self, args, reply, channel_id):
        self.state.enabled_channels.discard(channel_id)
        self.state.sessions.pop(channel_id, None)
        self.state.save()
        await reply("The bot no longer listens in this channel and its Devin session was forgotten.")

    async def _cmd_channels(self, args, reply):
        ids = sorted(self.state.enabled_channels)
        await reply("Enabled channels: " + (", ".join(f"<#{i}>" for i in ids) if ids else "none. Use `@bot !enable` in a channel."))

    async def _cmd_status(self, args, reply, channel_id):
        r, st = self.runner, self.state
        if r.busy:
            busy = f"yes, started {int(time.monotonic() - r.started_at)}s ago by {r.who}"
        else:
            busy = "no"
        await reply(
            f"Busy: {busy}\n"
            f"Model: `{st.model}`\n"
            f"Session in this channel: {'`' + st.sessions[channel_id] + '`' if channel_id in st.sessions else 'none yet, the next task starts one'}\n"
            f"Workdir: `{self.settings.workdir}`"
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

    async def _cmd_shell(self, rest, reply):
        s = self.settings
        if not s.enable_shell_command:
            await reply("The !shell command is disabled on this bot (ENABLE_SHELL_COMMAND=false).")
            return
        if not rest:
            await reply("Usage: !shell <command>")
            return
        if ENV_DUMP.search(rest):
            await reply(SHELL_ENV_WARNING)
        result = await self.shell.run(rest)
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
    def _secret_values(self) -> list[str]:
        """Secrets of this container, masked in `!shell` output."""
        values = [os.environ.get(n, "") for n in SECRET_ENV_NAMES]
        return [*values, self.settings.discord_token]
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
        if not self.is_allowed(author_id, guild_id, channel_id):
            await reply("You are not allowed to use this bot.")
            return
        try:
            form = parse_form(name, target, env_text, headers_text)
        except McpInputError as e:
            await reply(str(e))
            return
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
