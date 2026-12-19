"""Selects the chat platform adapter."""

import os
import sys


def main() -> None:
    platform = (os.environ.get("BRIDGE_PLATFORM") or "discord").strip().lower()
    if platform == "slack":
        from .slack_adapter import main as run
    elif platform == "discord":
        from .discord_adapter import main as run
    else:
        print("ERROR: BRIDGE_PLATFORM must be discord or slack", file=sys.stderr)
        sys.exit(2)
    run()


if __name__ == "__main__":
    main()
