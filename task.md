# Autonomous Setup Prompt: Hermes Agent + Devin CLI (SWE-2.1) + Telegram Gateway on EC2

Copy and paste the entire prompt below into an agent running on your EC2 instance (or into your local agent connected to EC2 via SSH) to automatically configure Hermes Agent to receive Telegram messages and delegate all coding work to your unlimited local `devin` CLI (`swe-2.1`) instance.

---

## Prompt to Execute

```markdown
# Task: Configure Hermes Agent with Telegram Gateway & Local Devin CLI (SWE-2.1) Delegation

You are setting up an autonomous, always-on coding environment on this Ubuntu/Linux EC2 instance. Your goal is to wire up **Hermes Agent** as the Telegram gateway and orchestrator, while delegating all repository analysis, coding, debugging, and testing tasks to the local **Devin CLI** (`--model swe-2.1`) so that all heavy coding runs locally on EC2 under the unlimited SWE-2.1 CLI promotion.

## Environment Inputs (Fill These In Before Running)
- `TELEGRAM_BOT_TOKEN`: "<YOUR_BOT_TOKEN_FROM_BOTFATHER>"
- `TELEGRAM_ALLOWED_USERS`: "<YOUR_NUMERIC_TELEGRAM_ID,TEAMMATE_ID>"
- `TELEGRAM_ALLOWED_GROUPS`: "<OPTIONAL_GROUP_CHAT_ID_OR_LEAVE_EMPTY>"
- `TARGET_REPO_DIR`: "/home/ubuntu/workspace/my-repo"
- `DEVIN_MODEL`: "swe-2.1"

---

## Step 1: Verify Prerequisites & Devin CLI Non-Interactive Execution
1. Check that `node`, `git`, `curl`, `hermes`, and `devin` are installed and available in `$PATH` (including `$HOME/.local/bin`).
   - If `devin` is missing, install it via `curl -fsSL [https://cli.devin.ai/install.sh](https://cli.devin.ai/install.sh) | bash` and verify authentication (`devin auth status` or prompt the user if `devin auth login` is required).
   - If `hermes` is missing, check standard installation paths (`~/.local/bin/hermes` or `/usr/local/bin/hermes`) and add them to `~/.bashrc` and systemd `PATH`.
2. Ensure `TARGET_REPO_DIR` exists and is an initialized git repository.
3. Add temporary Telegram media directories to `.gitignore` inside `TARGET_REPO_DIR` so downloaded screenshots or generated charts are never committed accidentally:
   ```bash
   mkdir -p "$TARGET_REPO_DIR/.telegram-inbox" "$TARGET_REPO_DIR/.telegram-outbox"
   grep -qxF '.telegram-inbox/' "$TARGET_REPO_DIR/.gitignore" 2>/dev/null || printf "\n.telegram-inbox/\n.telegram-outbox/\n" >> "$TARGET_REPO_DIR/.gitignore"


   Run a non-interactive smoke test of Devin CLI using swe-2.1 to confirm it executes locally without hanging on interactive prompts:

Bash
cd "$TARGET_REPO_DIR" && devin --model swe-2.1 --permission-mode bypass --respect-workspace-trust false -p "Reply with the exact word: READY"
(If swe-2.1 is not recognized, run devin models list to find the exact SWE-2.1 model slug and use that slug in all subsequent steps).

Step 2: Create a Safe Wrapper Script for Devin CLI Execution
Create an executable wrapper script at /home/ubuntu/.local/bin/devin-swe-task that:

Prevents concurrent devin executions from colliding on the same git working tree using flock.

Clears .telegram-outbox/ before each run so any images/screenshots generated during the task can be cleanly returned to Telegram.

Supports starting a fresh session (--fresh) or continuing the existing session (--continue) in TARGET_REPO_DIR.

Create /home/ubuntu/.local/bin/devin-swe-task with the following content and chmod +x it:

Bash
#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="${DEVIN_WORKDIR:-/home/ubuntu/workspace/my-repo}"
MODEL="${DEVIN_MODEL:-swe-2.1}"
LOCK_FILE="/tmp/devin-swe-task.lock"
STATE_FILE="/tmp/devin-session-active"

MODE="continue"
if [[ "${1:-}" == "--fresh" ]]; then
  MODE="fresh"
  shift
fi

PROMPT="$*"
if [[ -z "$PROMPT" ]]; then
  echo "Error: No task prompt provided." >&2
  exit 1
fi

mkdir -p "$REPO_DIR/.telegram-inbox" "$REPO_DIR/.telegram-outbox"

exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "BUSY: Devin CLI is currently executing another task in $REPO_DIR. Please wait until it finishes."
  exit 2
fi

rm -rf "${REPO_DIR:?}/.telegram-outbox/"*

CONTINUE_FLAG=()
if [[ "$MODE" == "continue" && -f "$STATE_FILE" ]]; then
  CONTINUE_FLAG=("--continue")
fi

cd "$REPO_DIR"
FULL_PROMPT="$PROMPT

[System Note]: If you generate any screenshots, diagrams, or images for the user, save them inside .telegram-outbox/ (e.g. .telegram-outbox/result.png) and mention their file paths in your response."

devin \
  --model "$MODEL" \
  --permission-mode bypass \
  --respect-workspace-trust false \
  "${CONTINUE_FLAG[@]}" \
  -p "$FULL_PROMPT"

touch "$STATE_FILE"
Test the wrapper script directly:

Bash
/home/ubuntu/.local/bin/devin-swe-task --fresh "Check git status and reply with OK"
Step 3: Configure Hermes Agent Delegation Rules (AGENTS.md)
Configure Hermes Agent's global instructions (~/.hermes/AGENTS.md) and repository instructions ($TARGET_REPO_DIR/AGENTS.md) so Hermes acts strictly as a lightweight Telegram coordinator and delegates all coding, file inspection, debugging, git operations, and test runs to devin-swe-task:

Write the following into ~/.hermes/AGENTS.md (creating ~/.hermes if needed):

Markdown
# Hermes + Devin CLI (SWE-2.1) Orchestration Rules

## Primary Execution Rule
You are connected to Telegram as a team coordinator. For ANY task involving:
- Reading, writing, refactoring, or debugging code
- Running tests, builds, linters, or shell commands inside `/home/ubuntu/workspace/my-repo`
- Git commits, diffs, branch management, or PR preparation
- Analyzing screenshots or generating visual outputs/charts

**DO NOT write or edit code yourself.** Always delegate the full task to the local Devin CLI (`swe-2.1`) via your terminal/bash tool using:
```bash
/home/ubuntu/.local/bin/devin-swe-task "<detailed prompt including the sender's request and any @.telegram-inbox/<file> paths>"
Session Reset Rule
If the user asks to start a fresh session, reset context, or says /new, run:/home/ubuntu/.local/bin/devin-swe-task --fresh "<task prompt>"

Otherwise, omit --fresh so Devin preserves multi-turn context (--continue).

Group Chat & Attribution Rule
Always include who requested the task (e.g., [Requested by @username]) inside the prompt passed to devin-swe-task so shared group conversations remain clear.

If devin-swe-task returns BUSY:, inform the user immediately that another task is currently running and ask them to retry shortly.

Returning Output & Images to Telegram
Summarize Devin's response clearly and concisely for Telegram.

Check /home/ubuntu/workspace/my-repo/.telegram-outbox/ after every run. If any image files (.png, .jpg, .webp) were created there, send them back to the Telegram chat as photo attachments alongside your summary.


---

## Step 4: Configure Hermes Telegram Gateway & Background Service
1. Configure Hermes's gateway environment variables (`~/.hermes/.env` or Hermes config file—inspect `hermes gateway --help` and `~/.hermes/` to match the installed Hermes version's exact config schema):
   - Set `TELEGRAM_BOT_TOKEN` to the provided token.
   - Set `TELEGRAM_ALLOWED_USERS` to the provided numeric user IDs so unauthorized Telegram accounts are ignored.
   - If `TELEGRAM_ALLOWED_GROUPS` is provided, restrict group access to those chat IDs.
   - Ensure group mention/reply gating is enabled so the bot in a shared Telegram group only responds when `@mentioned`, replied to, or invoked via command, rather than interrupting normal teammate chat.
2. Enable and start Hermes Gateway as a persistent background service (`hermes gateway install` / `hermes gateway start`, or create a `systemd` unit `hermes-gateway.service` with `Restart=always` and `PATH` containing `/home/ubuntu/.local/bin`).
3. Verify the background service is active (`hermes gateway status` and `systemctl status` if applicable) and confirm no errors appear in the gateway logs.

---

## Step 5: Final Verification Report
Once complete, output a concise verification checklist confirming:
1. Exact `devin` CLI version and verified `swe-2.1` model slug.
2. Path and permissions of `/home/ubuntu/.local/bin/devin-swe-task`.
3. Confirmation that `~/.hermes/AGENTS.md` is configured to delegate coding tasks to `devin-swe-task`.
4. Status of the running Hermes Telegram gateway service and instructions for testing