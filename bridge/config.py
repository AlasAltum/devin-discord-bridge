"""Environment settings and persisted state."""

import json
import logging
import os
import re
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


GENERIC_ID = re.compile(r"^[A-Za-z0-9]+$")
def _ids(raw: str) -> set[str] | None:
    """Parse a comma-separated list of platform IDs; None if any item has an impossible character."""
    items = [i.strip() for i in raw.split(",") if i.strip()]
    if not all(GENERIC_ID.fullmatch(i) for i in items):
        return None
    return set(items)


def _platform_ids_valid(platform: str, values: set[str], kind: str) -> bool:
    if platform == "slack":
        pattern = {
            "user": re.compile(r"^[UW][A-Z0-9]+$"),
            "workspace": re.compile(r"^T[A-Z0-9]+$"),
            "channel": re.compile(r"^[CDG][A-Z0-9]+$"),
        }[kind]
        return all(pattern.fullmatch(v) for v in values)
    return all(v.isascii() and v.isdigit() for v in values)


def _repo_folder_safe(value) -> bool:
    """True when a persisted repository folder is one harmless path component."""
    return (
        isinstance(value, str)
        and value not in ("", ".", "..")
        and "/" not in value
        and "\\" not in value
        and "\x00" not in value
        and ".." not in value
    )


@dataclass(frozen=True)
class Settings:
    allowed_user_ids: frozenset[str]
    allowed_guild_ids: frozenset[str]  # Discord guilds or Slack workspaces
    allowed_channel_ids: frozenset[str]
    allowed_bot_ids: frozenset[str]
    default_model: str
    workdir: Path
    data_dir: Path
    platform: str = "discord"
    discord_token: str | None = field(default=None, repr=False)
    slack_bot_token: str | None = field(default=None, repr=False)
    slack_app_token: str | None = field(default=None, repr=False)
    devin_bin: str = "devin"
    lock_file: str = "/tmp/devin-bridge.lock"
    enable_shell_command: bool = False
    shell_timeout: int = 120
    shell_max_output: int = 20000

    def __post_init__(self) -> None:
        """Normalise IDs so direct construction and older tests can use Discord integers."""
        for name in ("allowed_user_ids", "allowed_guild_ids", "allowed_channel_ids", "allowed_bot_ids"):
            object.__setattr__(self, name, frozenset(str(i) for i in getattr(self, name)))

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

    @property
    def token_values(self) -> list[str]:
        """Platform secrets, for masking shell output. Never logged."""
        return [t for t in (self.discord_token, self.slack_bot_token, self.slack_app_token) if t]

    @classmethod
    def from_env(cls, env=None) -> "Settings":
        env = os.environ if env is None else env
        problems: list[str] = []

        def get(name: str) -> str:
            return (env.get(name) or "").strip()

        def first(primary: str, legacy: str | None = None) -> str:
            return get(primary) or (get(legacy) if legacy else "")

        platform = (get("BRIDGE_PLATFORM") or "discord").lower()
        if platform not in ("discord", "slack"):
            problems.append("BRIDGE_PLATFORM must be discord or slack")

        for name in ("DEVIN_MODEL", "DEVIN_WORKDIR", "DATA_DIR"):
            if not get(name):
                problems.append(f"{name} is missing")
        if platform == "discord" and not get("DISCORD_BOT_TOKEN"):
            problems.append("DISCORD_BOT_TOKEN is missing")
        if platform == "slack":
            for name in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN"):
                if not get(name):
                    problems.append(f"{name} is missing")

        users_raw = first("ALLOWED_USER_IDS", "DISCORD_ALLOWED_USER_IDS")
        users = _ids(users_raw)
        if not users_raw:
            problems.append("ALLOWED_USER_IDS is missing")
        elif users is None:
            problems.append("ALLOWED_USER_IDS must be comma-separated platform user IDs")
        elif not users:
            problems.append("ALLOWED_USER_IDS must list at least one user ID")

        optional: dict[str, set[str]] = {}
        raw_optional = {
            "ALLOWED_WORKSPACE_IDS": first("ALLOWED_WORKSPACE_IDS", "DISCORD_ALLOWED_GUILD_IDS"),
            "ALLOWED_CHANNEL_IDS": first("ALLOWED_CHANNEL_IDS", "DISCORD_ALLOWED_CHANNEL_IDS"),
            "ALLOWED_BOT_IDS": first("ALLOWED_BOT_IDS", "DISCORD_ALLOWED_BOT_IDS"),
        }
        for name, raw in raw_optional.items():
            parsed = _ids(raw)
            if parsed is None:
                problems.append(f"{name} must be comma-separated platform IDs")
            else:
                optional[name] = parsed

        if users is not None and not _platform_ids_valid(platform, users, "user"):
            kind = "Slack user IDs starting with U or W" if platform == "slack" else "numeric Discord IDs"
            problems.append(f"ALLOWED_USER_IDS must be {kind}")
        kinds = {"ALLOWED_WORKSPACE_IDS": "workspace", "ALLOWED_CHANNEL_IDS": "channel", "ALLOWED_BOT_IDS": "user"}
        slack_kinds = {
            "ALLOWED_WORKSPACE_IDS": "Slack workspace IDs starting with T",
            "ALLOWED_CHANNEL_IDS": "Slack channel IDs starting with C, D or G",
            "ALLOWED_BOT_IDS": "Slack user IDs starting with U or W",
        }
        for name, values in optional.items():
            if not _platform_ids_valid(platform, values, kinds[name]):
                kind = slack_kinds[name] if platform == "slack" else "numeric Discord IDs"
                problems.append(f"{name} must be {kind}")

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
            platform=platform,
            discord_token=get("DISCORD_BOT_TOKEN") or None,
            slack_bot_token=get("SLACK_BOT_TOKEN") or None,
            slack_app_token=get("SLACK_APP_TOKEN") or None,
            allowed_user_ids=frozenset(users),
            allowed_guild_ids=frozenset(optional["ALLOWED_WORKSPACE_IDS"]),
            allowed_channel_ids=frozenset(optional["ALLOWED_CHANNEL_IDS"]),
            allowed_bot_ids=frozenset(optional["ALLOWED_BOT_IDS"]),
            default_model=get("DEVIN_MODEL"),
            workdir=Path(get("DEVIN_WORKDIR")),
            data_dir=Path(get("DATA_DIR")),
            devin_bin=get("DEVIN_BIN") or "devin",
            lock_file=get("LOCK_FILE") or "/tmp/devin-bridge.lock",
            enable_shell_command=shell_flag == "true",
            shell_timeout=shell_timeout,
            shell_max_output=shell_max_output,
        )


@dataclass
class State:
    """Saved on disk: the model, the channels the bot listens to, and one Devin session per channel."""
    model: str
    enabled_channels: set[str] = field(default_factory=set)
    repos: dict[str, str] = field(default_factory=dict)  # channel id -> repository folder, relative to the channels folder
    sessions: dict[str, str] = field(default_factory=dict)  # channel id -> Devin session id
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
            state.enabled_channels = {str(c) for c in data.get("enabled_channels", [])}
            state.sessions = {str(k): v for k, v in data.get("sessions", {}).items() if isinstance(v, str) and v}
            state.repos = {str(k): v for k, v in data.get("repos", {}).items() if isinstance(v, str) and v}
            if any(not _repo_folder_safe(v) for v in state.repos.values()):
                raise ValueError("repos")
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
                        "sessions": self.sessions,
                        "repos": self.repos,
                    },
                    f,
                )
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
