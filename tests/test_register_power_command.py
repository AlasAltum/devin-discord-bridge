import importlib.util
from pathlib import Path


def load_module():
    path = Path(__file__).parents[1] / "scripts" / "register-power-command.py"
    spec = importlib.util.spec_from_file_location("register_power_command", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_power_command_has_on_off_status_subcommands():
    command = load_module().command_payload(guild_scoped=True)
    assert command["type"] == 1
    assert command["name"] == "power"
    assert [option["name"] for option in command["options"]] == ["on", "off", "status"]
    assert all(option["type"] == 1 for option in command["options"])
    assert all(option["options"][0]["name"] == "bot" for option in command["options"])


def test_global_only_fields_are_removed_for_guild_commands():
    module = load_module()
    global_command = module.command_payload(guild_scoped=False)
    guild_command = module.command_payload(guild_scoped=True)
    assert global_command["contexts"] == [0]
    assert global_command["integration_types"] == [0]
    assert "contexts" not in guild_command
    assert "integration_types" not in guild_command
