#!/usr/bin/env python3
"""Register /power for the separate Discord control application.

Usage: scripts/register-power-command.py <application-id> [guild-id]
The bot token is read from DISCORD_CONTROL_BOT_TOKEN or prompted without echoing.
With a guild ID the command is registered in that guild immediately. Without it
the command is global and can take time to propagate.
"""

import copy
import getpass
import json
import os
import sys
import urllib.error
import urllib.request

API = "https://discord.com/api/v10"

COMMAND = {
    "type": 1,
    "name": "power",
    "description": "Turn a Devin bridge service on or off, or show status",
    "contexts": [0],
    "integration_types": [0],
    "options": [
        {
            "type": 1,
            "name": action,
            "description": description,
            "options": [
                {
                    "type": 3,
                    "name": "bot",
                    "description": "Bot key, required when more than one bot exists",
                    "required": False,
                },
            ],
        }
        for action, description in [
            ("on", "Start one task"),
            ("off", "Set desired count to 0"),
            ("status", "Show desired and running task counts"),
        ]
    ],
}


def command_payload(guild_scoped: bool) -> dict:
    command = copy.deepcopy(COMMAND)
    if guild_scoped:
        command.pop("contexts", None)
        command.pop("integration_types", None)
    return command


def usage() -> int:
    print("usage: scripts/register-power-command.py <application-id> [guild-id]", file=sys.stderr)
    return 2


def main() -> int:
    if len(sys.argv) not in (2, 3):
        return usage()
    application_id = sys.argv[1]
    guild_id = sys.argv[2] if len(sys.argv) == 3 else None
    if not application_id.isdigit() or (guild_id is not None and not guild_id.isdigit()):
        print("application-id and guild-id must be numeric Discord IDs", file=sys.stderr)
        return 2

    token = os.environ.get("DISCORD_CONTROL_BOT_TOKEN")
    if not token:
        token = getpass.getpass("Discord control bot token: ")
    if not token:
        print("empty bot token", file=sys.stderr)
        return 2

    command = command_payload(guild_id is not None)
    if guild_id:
        url = f"{API}/applications/{application_id}/guilds/{guild_id}/commands"
        scope = f"guild {guild_id}"
    else:
        url = f"{API}/applications/{application_id}/commands"
        scope = "global"

    request = urllib.request.Request(
        url,
        data=json.dumps([command]).encode(),
        method="PUT",
        headers={
            "Authorization": f"Bot {token}",
            "Content-Type": "application/json",
            "User-Agent": "devin-bridge-power-control",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            if response.status not in (200, 201):
                print(f"Discord API returned HTTP {response.status}", file=sys.stderr)
                return 1
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors="replace")[:500]
        print(f"Discord API returned HTTP {error.code}: {detail}", file=sys.stderr)
        return 1
    except urllib.error.URLError as error:
        print(f"Discord API request failed: {error.reason}", file=sys.stderr)
        return 1

    print(f"Registered /power as a {scope} command.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
