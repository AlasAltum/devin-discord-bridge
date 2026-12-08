"""Environment settings and persisted state."""

import json
import logging
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("bridge.config")


class ConfigError(Exception):
    pass


def _int_in_range(raw: str, default: int, low: int, high: int) -> int | None:
    """Parse a decimal integer in [low, high]; the default if empty; None if invalid."""
    if not raw:
        return default
    if not (raw.isascii() and raw.isdigit()) or not low <= int(raw) <= high:
        return None
    return int(raw)


def _ids(raw: str) -> set[int] | None:
    """Parse a comma-separated list of digits; None if any item is not digits."""
    items = [i.strip() for i in raw.split(",") if i.strip()]
    if not all(i.isascii() and i.isdigit() for i in items):
        return None
    return {int(i) for i in items}


@dataclass(frozen=True)
class Settings:
    discord_token: str = field(repr=False)
    allowed_user_ids: frozenset[int]
    allowed_guild_ids: frozenset[int]
    allowed_channel_ids: frozenset[int]
    allowed_bot_ids: frozenset[int]
    default_model: str
    workdir: Path
    data_dir: Path
    devin_bin: str = "devin"
    lock_file: str = "/tmp/devin-bridge.lock"
    enable_shell_command: bool = True
    shell_timeout: int = 120
    shell_max_output: int = 20000

    @property
    def state_file(self) -> Path:
        return self.data_dir / "bridge" / "state.json"

    @property
    def channels_dir(self) -> Path:
        return self.data_dir / "workspace" / "channels"

    @property
    def inbox(self) -> Path:
        return self.data_dir / "inbox"

    @property
    def outbox(self) -> Path:
        return self.data_dir / "outbox"

    @classmethod
    def from_env(cls, env=None) -> "Settings":
        env = os.environ if env is None else env
        problems: list[str] = []

        def get(name: str) -> str:
            return (env.get(name) or "").strip()

        for name in ("DISCORD_BOT_TOKEN", "DEVIN_MODEL", "DEVIN_WORKDIR", "DATA_DIR"):
            if not get(name):
                problems.append(f"{name} is missing")

        users = _ids(get("DISCORD_ALLOWED_USER_IDS"))
        if not get("DISCORD_ALLOWED_USER_IDS"):
            problems.append("DISCORD_ALLOWED_USER_IDS is missing")
        elif users is None:
            problems.append("DISCORD_ALLOWED_USER_IDS must be comma-separated digits")
        elif not users:
            problems.append("DISCORD_ALLOWED_USER_IDS must list at least one user ID")

        optional: dict[str, set[int]] = {}
        for name in ("DISCORD_ALLOWED_GUILD_IDS", "DISCORD_ALLOWED_CHANNEL_IDS", "DISCORD_ALLOWED_BOT_IDS"):
            parsed = _ids(get(name))
            if parsed is None:
                problems.append(f"{name} must be comma-separated digits")
            else:
                optional[name] = parsed

        shell_flag = get("ENABLE_SHELL_COMMAND").lower()
        if shell_flag not in ("", "true", "false"):
            problems.append("ENABLE_SHELL_COMMAND must be true or false")
        shell_timeout = _int_in_range(get("SHELL_TIMEOUT_SECONDS"), 120, 1, 3600)
        if shell_timeout is None:
            problems.append("SHELL_TIMEOUT_SECONDS must be an integer from 1 to 3600")
        shell_max_output = _int_in_range(get("SHELL_MAX_OUTPUT_BYTES"), 20000, 1, 1000000)
        if shell_max_output is None:
            problems.append("SHELL_MAX_OUTPUT_BYTES must be an integer from 1 to 1000000")
        if problems:
            raise ConfigError("invalid configuration: " + "; ".join(problems))

        return cls(
            discord_token=get("DISCORD_BOT_TOKEN"),
            allowed_user_ids=frozenset(users),
            allowed_guild_ids=frozenset(optional["DISCORD_ALLOWED_GUILD_IDS"]),
            allowed_channel_ids=frozenset(optional["DISCORD_ALLOWED_CHANNEL_IDS"]),
            allowed_bot_ids=frozenset(optional["DISCORD_ALLOWED_BOT_IDS"]),
            default_model=get("DEVIN_MODEL"),
            workdir=Path(get("DEVIN_WORKDIR")),
            data_dir=Path(get("DATA_DIR")),
            devin_bin=get("DEVIN_BIN") or "devin",
            lock_file=get("LOCK_FILE") or "/tmp/devin-bridge.lock",
            enable_shell_command=shell_flag != "false",
            shell_timeout=shell_timeout,
            shell_max_output=shell_max_output,
        )


@dataclass
class State:
    """Saved on disk: the model, the channels the bot listens to, and one Devin session per channel."""
    model: str
    enabled_channels: set[int] = field(default_factory=set)
    repos: dict[int, str] = field(default_factory=dict)  # channel id -> repository folder, relative to the channels folder
    sessions: dict[int, str] = field(default_factory=dict)  # channel id -> Devin session id
    path: Path | None = field(default=None, repr=False, compare=False)

    @classmethod
    def load(cls, path: Path, default_model: str) -> "State":
        state = cls(model=default_model, path=path)
        try:
            data = json.loads(path.read_text())
            model = data["model"]
            if not isinstance(model, str) or not model:
                raise ValueError("model")
            state.model = model
            state.enabled_channels = {int(c) for c in data.get("enabled_channels", [])}
            state.sessions = {int(k): v for k, v in data.get("sessions", {}).items() if isinstance(v, str) and v}
            state.repos = {int(k): v for k, v in data.get("repos", {}).items() if isinstance(v, str) and v}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            log.warning("state file %s is unreadable, using defaults", path)
            state.model, state.enabled_channels, state.sessions, state.repos = default_model, set(), {}, {}
        return state

    def save(self) -> None:
        assert self.path is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".state-")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(
                    {
                        "model": self.model,
                        "enabled_channels": sorted(self.enabled_channels),
                        "sessions": {str(k): v for k, v in self.sessions.items()},
                        "repos": {str(k): v for k, v in self.repos.items()},
                    },
                    f,
                )
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
