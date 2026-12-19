import json
import logging

import pytest

from bridge.config import ConfigError, Settings, State

GOOD = {
    "DISCORD_BOT_TOKEN": "tok",
    "ALLOWED_USER_IDS": "1, 2",
    "DEVIN_MODEL": "swe-2-1-high",
    "DEVIN_WORKDIR": "/data/workspace/repo",
    "DATA_DIR": "/data",
}
SLACK_GOOD = {
    "BRIDGE_PLATFORM": "slack",
    "SLACK_BOT_TOKEN": "xoxb-token",
    "SLACK_APP_TOKEN": "xapp-token",
    "ALLOWED_USER_IDS": "U123,U456",
    "DEVIN_MODEL": "swe-2-1-high",
    "DEVIN_WORKDIR": "/data/workspace/repo",
    "DATA_DIR": "/data",
}


def test_from_env_ok_and_derived_paths():
    s = Settings.from_env(GOOD)
    assert s.platform == "discord"
    assert s.allowed_user_ids == {"1", "2"}
    assert s.allowed_guild_ids == frozenset() and s.allowed_channel_ids == frozenset()
    assert s.devin_bin == "devin" and s.lock_file == "/tmp/devin-bridge.lock"
    assert str(s.state_file) == "/data/bridge/state.json"
    assert str(s.outbox) == "/data/outbox"


def test_legacy_discord_id_variables_are_accepted():
    env = {**GOOD, "ALLOWED_USER_IDS": "", "DISCORD_ALLOWED_USER_IDS": "1,2",
           "DISCORD_ALLOWED_GUILD_IDS": "10", "DISCORD_ALLOWED_CHANNEL_IDS": "20"}
    s = Settings.from_env(env)
    assert s.allowed_user_ids == {"1", "2"}
    assert s.allowed_guild_ids == {"10"} and s.allowed_channel_ids == {"20"}


def test_slack_from_env():
    env = {**SLACK_GOOD, "ALLOWED_WORKSPACE_IDS": "T123", "ALLOWED_CHANNEL_IDS": "C123,C456"}
    s = Settings.from_env(env)
    assert s.platform == "slack"
    assert s.allowed_user_ids == {"U123", "U456"}
    assert s.allowed_guild_ids == {"T123"} and s.allowed_channel_ids == {"C123", "C456"}
    assert s.discord_token is None
    assert s.token_values == ["xoxb-token", "xapp-token"]


def test_optional_lists_and_overrides():
    env = {**GOOD, "ALLOWED_WORKSPACE_IDS": "10", "ALLOWED_CHANNEL_IDS": "20,30",
           "ALLOWED_BOT_IDS": "40", "DEVIN_BIN": "/x/devin", "LOCK_FILE": "/x/lock"}
    s = Settings.from_env(env)
    assert s.allowed_guild_ids == {"10"} and s.allowed_channel_ids == {"20", "30"}
    assert s.allowed_bot_ids == {"40"}
    assert s.devin_bin == "/x/devin" and s.lock_file == "/x/lock"


def test_all_missing_reported_at_once():
    with pytest.raises(ConfigError) as e:
        Settings.from_env({})
    msg = str(e.value)
    for name in ("DISCORD_BOT_TOKEN", "ALLOWED_USER_IDS", "DEVIN_MODEL", "DEVIN_WORKDIR", "DATA_DIR"):
        assert name in msg


def test_slack_missing_tokens_reported():
    with pytest.raises(ConfigError) as e:
        Settings.from_env({k: v for k, v in SLACK_GOOD.items() if k not in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN")})
    assert "SLACK_BOT_TOKEN" in str(e.value) and "SLACK_APP_TOKEN" in str(e.value)


@pytest.mark.parametrize("value", ["", "  ", ",", " , "])
def test_empty_allow_list_rejected(value):
    with pytest.raises(ConfigError, match="ALLOWED_USER_IDS"):
        Settings.from_env({**GOOD, "ALLOWED_USER_IDS": value})


@pytest.mark.parametrize("name", ["ALLOWED_USER_IDS", "ALLOWED_WORKSPACE_IDS", "ALLOWED_CHANNEL_IDS"])
@pytest.mark.parametrize("value", ["abc", "1,x", "-5", "1.5"])
def test_non_digit_discord_ids_rejected(name, value):
    with pytest.raises(ConfigError, match=name):
        Settings.from_env({**GOOD, name: value})


@pytest.mark.parametrize("name", ["ALLOWED_USER_IDS", "ALLOWED_WORKSPACE_IDS", "ALLOWED_CHANNEL_IDS"])
@pytest.mark.parametrize("value", ["abc", "123", "U123,x", "-U123", "U12.3"])
def test_invalid_slack_ids_rejected(name, value):
    with pytest.raises(ConfigError, match=name):
        Settings.from_env({**SLACK_GOOD, name: value})


def test_invalid_platform_rejected():
    with pytest.raises(ConfigError, match="BRIDGE_PLATFORM"):
        Settings.from_env({**GOOD, "BRIDGE_PLATFORM": "teams"})


def test_tokens_not_in_repr():
    assert "tok" not in repr(Settings.from_env(GOOD))
    slack = repr(Settings.from_env(SLACK_GOOD))
    assert "xoxb-token" not in slack and "xapp-token" not in slack


def test_state_round_trip(tmp_path):
    path = tmp_path / "bridge" / "state.json"
    st = State.load(path, "default")
    assert (st.model, st.sessions, st.enabled_channels) == ("default", {}, set())
    st.model, st.sessions, st.enabled_channels = "other", {"5": "plum-bean"}, {"5", "6"}
    st.save()
    again = State.load(path, "default")
    assert (again.model, again.sessions, again.enabled_channels) == ("other", {"5": "plum-bean"}, {"5", "6"})


def test_numeric_state_keys_load_as_strings(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"model": "m", "enabled_channels": [100], "sessions": {"100": "s"}, "repos": {"100": "r"}}))
    st = State.load(path, "default")
    assert st.enabled_channels == {"100"} and st.sessions == {"100": "s"} and st.repos == {"100": "r"}


def test_corrupt_state_falls_back_without_logging_contents(tmp_path, caplog):
    path = tmp_path / "state.json"
    path.write_text("SECRET-GARBAGE{")
    with caplog.at_level(logging.WARNING):
        st = State.load(path, "default")
    assert (st.model, st.sessions, st.enabled_channels) == ("default", {}, set())
    assert "SECRET-GARBAGE" not in caplog.text
    assert "unreadable" in caplog.text


@pytest.mark.parametrize("data", [[], {"model": ""}, {"model": 5}, {"continue_session": True}])
def test_invalid_state_shapes_fall_back(tmp_path, data):
    path = tmp_path / "state.json"
    path.write_text(json.dumps(data))
    assert State.load(path, "default").model == "default"


@pytest.mark.parametrize("folder", ["../outside", "a/b", "..", ".", "a\\b", "x..y"])
def test_state_repo_paths_cannot_escape_the_channels_directory(tmp_path, folder):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"model": "m", "repos": {"100": folder}}))
    st = State.load(path, "default")
    assert st.repos == {} and st.model == "default"


def test_state_repo_paths_allow_generated_names_with_dots_and_colons(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"model": "m", "repos": {"100": "channel-C123:1234567890.123456"}}))
    st = State.load(path, "default")
    assert st.repos == {"100": "channel-C123:1234567890.123456"}


def test_atomic_save_leaves_no_temp_file(tmp_path):
    path = tmp_path / "bridge" / "state.json"
    st = State.load(path, "m")
    st.save()
    st.save()
    assert [p.name for p in path.parent.iterdir()] == ["state.json"]


def test_shell_defaults():
    s = Settings.from_env(GOOD)
    assert (s.enable_shell_command, s.shell_timeout, s.shell_max_output) == (False, 120, 20000)


@pytest.mark.parametrize("value, expected", [("true", True), ("TRUE", True), ("", False), ("false", False), ("FALSE", False), (" False ", False)])
def test_enable_shell_command_values(value, expected):
    assert Settings.from_env({**GOOD, "ENABLE_SHELL_COMMAND": value}).enable_shell_command is expected


@pytest.mark.parametrize("value", ["maybe", "0", "yes", "1"])
def test_enable_shell_command_invalid(value):
    with pytest.raises(ConfigError, match="ENABLE_SHELL_COMMAND"):
        Settings.from_env({**GOOD, "ENABLE_SHELL_COMMAND": value})


def test_shell_limits_parsed():
    s = Settings.from_env({**GOOD, "SHELL_TIMEOUT_SECONDS": "3600", "SHELL_MAX_OUTPUT_BYTES": "1"})
    assert (s.shell_timeout, s.shell_max_output) == (3600, 1)
    s = Settings.from_env({**GOOD, "SHELL_TIMEOUT_SECONDS": "1", "SHELL_MAX_OUTPUT_BYTES": "1000000"})
    assert (s.shell_timeout, s.shell_max_output) == (1, 1000000)


@pytest.mark.parametrize("name", ["SHELL_TIMEOUT_SECONDS", "SHELL_MAX_OUTPUT_BYTES"])
@pytest.mark.parametrize("value", ["0", "abc", "-1", "1.5", "3600000000"])
def test_shell_limits_invalid(name, value):
    with pytest.raises(ConfigError, match=name):
        Settings.from_env({**GOOD, name: value})
