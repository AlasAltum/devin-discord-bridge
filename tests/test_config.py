import json
import logging

import pytest

from bridge.config import ConfigError, Settings, State

GOOD = {
    "DISCORD_BOT_TOKEN": "tok",
    "DISCORD_ALLOWED_USER_IDS": "1, 2",
    "DEVIN_MODEL": "swe-2-1-high",
    "DEVIN_WORKDIR": "/data/workspace/repo",
    "DATA_DIR": "/data",
}


def test_from_env_ok_and_derived_paths():
    s = Settings.from_env(GOOD)
    assert s.allowed_user_ids == {1, 2}
    assert s.allowed_guild_ids == frozenset() and s.allowed_channel_ids == frozenset()
    assert s.devin_bin == "devin" and s.lock_file == "/tmp/devin-bridge.lock"
    assert str(s.state_file) == "/data/bridge/state.json"
    assert str(s.outbox) == "/data/outbox"


def test_optional_lists_and_overrides():
    env = {**GOOD, "DISCORD_ALLOWED_GUILD_IDS": "10", "DISCORD_ALLOWED_CHANNEL_IDS": "20,30",
           "DISCORD_ALLOWED_BOT_IDS": "40", "DEVIN_BIN": "/x/devin", "LOCK_FILE": "/x/lock"}
    s = Settings.from_env(env)
    assert s.allowed_guild_ids == {10} and s.allowed_channel_ids == {20, 30}
    assert s.allowed_bot_ids == {40}
    assert s.devin_bin == "/x/devin" and s.lock_file == "/x/lock"


def test_all_missing_reported_at_once():
    with pytest.raises(ConfigError) as e:
        Settings.from_env({})
    msg = str(e.value)
    for name in ("DISCORD_BOT_TOKEN", "DISCORD_ALLOWED_USER_IDS", "DEVIN_MODEL", "DEVIN_WORKDIR", "DATA_DIR"):
        assert name in msg


@pytest.mark.parametrize("value", ["", "  ", ",", " , "])
def test_empty_allow_list_rejected(value):
    with pytest.raises(ConfigError, match="DISCORD_ALLOWED_USER_IDS"):
        Settings.from_env({**GOOD, "DISCORD_ALLOWED_USER_IDS": value})


@pytest.mark.parametrize("name", ["DISCORD_ALLOWED_USER_IDS", "DISCORD_ALLOWED_GUILD_IDS", "DISCORD_ALLOWED_CHANNEL_IDS"])
@pytest.mark.parametrize("value", ["abc", "1,x", "-5", "1.5"])
def test_non_digit_ids_rejected(name, value):
    with pytest.raises(ConfigError, match=name):
        Settings.from_env({**GOOD, name: value})


def test_token_not_in_repr():
    assert "tok" not in repr(Settings.from_env(GOOD))


def test_state_round_trip(tmp_path):
    path = tmp_path / "bridge" / "state.json"
    st = State.load(path, "default")
    assert (st.model, st.sessions, st.enabled_channels) == ("default", {}, set())
    st.model, st.sessions, st.enabled_channels = "other", {5: "plum-bean"}, {5, 6}
    st.save()
    again = State.load(path, "default")
    assert (again.model, again.sessions, again.enabled_channels) == ("other", {5: "plum-bean"}, {5, 6})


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


def test_atomic_save_leaves_no_temp_file(tmp_path):
    path = tmp_path / "bridge" / "state.json"
    st = State.load(path, "m")
    st.save()
    st.save()
    assert [p.name for p in path.parent.iterdir()] == ["state.json"]


def test_shell_defaults():
    s = Settings.from_env(GOOD)
    assert (s.enable_shell_command, s.shell_timeout, s.shell_max_output) == (True, 120, 20000)


@pytest.mark.parametrize("value, expected", [("true", True), ("TRUE", True), ("", True), ("false", False), ("FALSE", False), (" False ", False)])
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
