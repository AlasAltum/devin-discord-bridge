"""Platform selector for the messaging bridge.

The core lives in bridge.handler; each platform has an adapter module. This
entry point stays small so another adapter can be added without changing the
core or the container image.
"""

import os


def main() -> None:
    platform = (os.environ.get("BRIDGE_PLATFORM") or "").strip().lower()
    if not platform:
        platform = "slack" if os.environ.get("SLACK_BOT_TOKEN") or os.environ.get("SLACK_APP_TOKEN") else "discord"
    if platform == "slack":
        from .slack_adapter import main as run
    elif platform == "discord":
        from .discord_adapter import main as run
    else:
        raise SystemExit("ERROR: BRIDGE_PLATFORM must be discord or slack")
    run()


if __name__ == "__main__":
    main()
