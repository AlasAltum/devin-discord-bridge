# Messaging to Devin CLI bridge

A template that connects a Discord or Slack bot to the Devin CLI. A message from an allow-listed user becomes a Devin task in a clone of your repository, and Devin's answer (plus any files it saves) comes back to the conversation. The Python bot and the Devin CLI run in one linux/arm64 Docker image on ECS Fargate, deployed with Terraform. Add a bot by adding an entry to the `bots` map. An optional, separate Discord control application can set the Fargate service's `desiredCount` through `/power`.

The messaging code is a small ports-and-adapters structure: `bridge/handler.py` is platform-independent, while `bridge/discord_adapter.py` and `bridge/slack_adapter.py` translate each platform's events, threads, files and commands. Discord is the original adapter; Slack uses Socket Mode, threaded replies and reactions for a UX closer to Devin cloud's Slack integration.

For the exact ordered bootstrap commands, see `AGENTS.md`.

## What you must provide

| Input | Secret? | Where it comes from | Where it goes | If missing |
|---|---|---|---|---|
| Discord bot token | yes | https://discord.com/developers/applications: New Application, Bot, enable the **Message Content** intent, Reset Token. Invite with scopes `bot` and `applications.commands` (the second one is needed for `/mcp-add`) and permissions View Channel, Send Messages, Attach Files, Read Message History (OAuth2 URL generator) | `discord_bot_tokens` map (key = bot key) in `infra/terraform.tfvars`, or `TF_VAR_discord_bot_tokens` (JSON map). Becomes `DISCORD_BOT_TOKEN` in the container | Variable validation rejects the configuration; without the intent the bot exits at startup |
| Slack bot token and app-level token | yes | Create an app from `slack-app-manifest.yaml` at https://api.slack.com/apps, install it in the workspace, copy the bot token (`xoxb`), and generate an app-level token (`xapp`) with `connections:write` for Socket Mode. Invite the bot to each channel | `slack_bot_tokens` and `slack_app_tokens` maps (key = bot key), or `TF_VAR_slack_bot_tokens` / `TF_VAR_slack_app_tokens`. Become `SLACK_BOT_TOKEN` and `SLACK_APP_TOKEN` | Variable validation rejects a Slack bot without both tokens; Socket Mode does not connect without the app-level token |
| Discord control application (optional) | token: yes, local only; public key: no | A separate application for `/power`. Copy the application ID and public key from General Information, and reset the bot token only to register the command. No Message Content intent. Authorize it in the guild with the `applications.commands` scope; the `bot` scope is not needed because interactions go to Lambda | `enable_power_control`, `power_control_discord_public_key`, `power_control_allowed_user_ids`, optional `power_control_allowed_guild_ids`. The token is never stored by Terraform; `scripts/register-power-command.py` prompts for it | `/power` is not deployed |
| Discord or Slack allowed user IDs | no | Discord: Settings, Advanced, Developer Mode on; right-click your name, Copy User ID. Slack: open your profile, More, Copy member ID (usually `U...`) | `bots.<key>.allowed_user_ids` (numeric strings for Discord, Slack IDs for Slack). Optional `allowed_guild_ids` means Discord server IDs or Slack workspace/team IDs; optional `allowed_channel_ids` means Discord or Slack channel IDs | Validation fails. An empty allow-list never starts: it fails closed |
| Devin credential | yes | Run `devin auth login` on your machine, then copy the value of `windsurf_api_key` from `~/.local/share/devin/credentials.toml`. There is no standalone API key. Never paste it into Discord or Slack | `devin_credential` in `infra/terraform.tfvars`, or `TF_VAR_devin_credential`. Becomes `DEVIN_CREDENTIAL`, which the entrypoint writes to the credentials file | Validation fails; the container refuses to start without it |
| AWS credentials of whoever runs Terraform | yes (never in files) | Terraform and the aws CLI use the standard AWS credential chain. Supported: an IAM role on the machine running Terraform (EC2 instance profile, CodeBuild, CI) with no profile and no keys; `aws sso login --profile <name>` plus `aws_profile`; or the `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and `AWS_SESSION_TOKEN` environment variables | Required `aws_region`, optional `aws_profile` (default `null`). Access keys are NOT put into Terraform files, NOT stored in the container and NOT needed by the bot at runtime | Terraform fails to authenticate |
| Deployer permissions | n/a | The deployer principal needs VPC/EC2 networking, ECS, ECR, EFS, IAM roles and policies, Secrets Manager, CloudWatch Logs and S3 | n/a | `terraform apply` fails with AccessDenied |
| State bucket name | no | Choose a globally unique name (3-63 characters: lowercase letters, digits, hyphens) | `state_bucket_name` in `bootstrap/terraform.tfvars`, then `bucket` in `bootstrap/backend.hcl` and `infra/backend.hcl` | Validation fails |
| Name prefix, bot key, platform, repository, model | no | Your choice. Bot key: 1-20 characters of `a-z0-9-`. Platform: `discord` (default) or `slack`. Repository (`repo_url`): the default repository for direct messages, an https URL without `@`. Each server/workspace channel gets its own repository with `!enable` | `name_prefix` (default `devin-bridge`); `bots.<key>.platform`; `bots.<key>.repo_url`; `bots.<key>.devin_model` (default `swe-2-1-high`). Optional per-bot switch `bots.<key>.enable_shell_command` (default `true`, no secret; becomes `ENABLE_SHELL_COMMAND`) | `repo_url` has no default and fails validation; the container exits if the clone fails |
| GitHub token (optional) | yes | Only for private repositories or pushing; also used by `gh`. A fine-grained token with Contents read (and write, to push) on that repository | `github_tokens` map (key = bot key) or `TF_VAR_github_tokens`. Becomes `GITHUB_TOKEN` | Public repositories work without it |
| Local tools | no | Terraform >= 1.10, AWS CLI v2, Docker with buildx able to build `linux/arm64` (on macOS, `colima start`), Python >= 3.11 and Node.js >= 18 for `scripts/verify.sh`, Session Manager plugin for ECS Exec | n/a | `scripts/verify.sh` reports what is missing |

Secrets in Terraform state: the Discord/Slack tokens and the Devin credential end up in the Terraform state. The state bucket is private, encrypted and versioned. Do not commit `terraform.tfvars` (git ignores it).

Quickstart, in order (exact commands in `AGENTS.md`, "Bootstrap, in order"):
1. `cp bootstrap/terraform.tfvars.example bootstrap/terraform.tfvars`, then set `aws_region` and `state_bucket_name`.
2. `terraform -chdir=bootstrap init` and `apply`, then migrate its state into the bucket using `bootstrap/backend.hcl`.
3. Copy `infra/terraform.tfvars.example` and `infra/backend.hcl.example`, set `aws_region`, `devin_credential`, the token map for your platform and `bots`, then `terraform -chdir=infra init -backend-config=backend.hcl`.
4. `terraform -chdir=infra apply -var service_desired_count=0`, run `scripts/build-push.sh`, then `terraform -chdir=infra apply`.
5. Send `!status` in Discord, or mention the Slack bot with `@bot !status` in Slack.

## Architecture

```
Discord gateway or Slack Socket Mode  <-- outbound websocket --  Fargate task (public subnet, no inbound rule)
                                                                     |  python -m bridge  +  devin CLI  +  Node.js, pnpm, uv, gh
                                                                     |-- EFS (per bot): /data = repo clone, state.json, HOME
                                                                     |-- Secrets Manager: platform tokens, Devin credential, GitHub token
                                                                     '-- ECR: image (pulled at start)
Task (public IPv4, no inbound rule) ---- IPv4 ----> Internet gateway
(optional, enable_nat_gateway = true: private subnet ---> NAT gateway ---> Internet gateway)

optional power control:
Discord /power --> API Gateway (public HTTPS) --> Lambda --> ECS UpdateService(desiredCount=0/1)
```

The VPC is IPv4 only, on purpose: GitHub does not accept IPv6 connections, so every outbound connection (GitHub, Discord or Slack, package registries) uses IPv4. By default the tasks run in public subnets and get a public IPv4 address, so they reach the internet through the internet gateway and no NAT gateway is needed. The security group has no inbound rule and nothing listens on a port, so the public address cannot be reached: the connection to the messaging platform is opened by the bot, never by the platform. With `enable_nat_gateway = true` the tasks run in private subnets with no public address and a NAT gateway (about 32 USD a month) carries their outbound traffic. The default VPC CIDR is `10.173.0.0/16`, chosen to be unlikely to overlap with other networks; change it with `vpc_cidr`. The bot keeps an outbound websocket connection to the Discord gateway or Slack Socket Mode (it is not an inbound webhook and not HTTP polling). Nothing listens on any port: there is no SSH, no load balancer, no public IP and no inbound security group rule, so neither the bridge nor the Devin CLI is reachable from the internet. Operators connect with ECS Exec (see "Connecting with SSM"). To use an existing VPC instead, set `use_existing_vpc = true`, `existing_vpc_id` and `existing_subnet_ids` (see below).

## Security

- Devin runs with all tools auto-approved (`--permission-mode bypass`). Every Discord or Slack user in the allow-list has code execution inside the container, with access to the repository, the Devin credential and the GitHub token if set. Only allow-list people you trust like that.
- `!shell` gives allow-listed users a shell in the container with no model in between. Devin already runs with all tools auto-approved, so they already have code execution, but if you do not want that, set `enable_shell_command = false` for the bot.
- The allow-list fails closed: an empty or missing platform user allow-list stops the bot at startup. Messages from other users are ignored.
- Slack output is escaped before posting, so task output cannot use Slack's `<!channel>`, user-mention or link control markup; channel references generated by the bridge itself remain links.
- `/power` uses a public API Gateway endpoint because Discord calls it over HTTPS. It is not possible to source-allow-list Discord: Discord does not publish stable egress IP ranges and cannot send an API Gateway API key header. The Lambda instead verifies Discord's Ed25519 `X-Signature-Ed25519` and `X-Signature-Timestamp` headers over the exact raw request body with the control application's public key, rejects stale timestamps, and only then checks the user and guild allow-lists. The public key is not a secret. The control bot token is never given to Lambda or Terraform. API Gateway throttles the route. Besides writing logs, the Lambda role can only describe or update the ECS services of this deployment and invoke itself asynchronously.
- The task role is minimal by default: ECS Exec channel access and mounting its own EFS file system. Anything you add with `task_role_managed_policy_arns` or `task_role_inline_policy_json` is available to every allow-listed user (see "IAM permissions of the agent"). Security groups have no ingress rules.
- Do not paste secrets in Discord.
- The Devin credential is the session token `windsurf_api_key` from `~/.local/share/devin/credentials.toml`. There is no standalone API key, and the `WINDSURF_API_KEY` environment variable is not honoured by `devin -p`. The container writes the credential file from `DEVIN_CREDENTIAL`.
- Terraform state contains the secret values. Keep the state bucket private.
- Secrets in the MCP config file: values entered through `/mcp-add` are stored in plaintext in `/data/home/.config/devin/mcp_config.json` (mode 600) on the bot's EFS file system. The file system is encrypted at rest (`encrypted = true`) and in-transit encryption is enforced on the mount (`transit_encryption = "ENABLED"`, with an IAM access point). Anyone who can run `!shell`, ECS Exec or a Devin task in the container can read that file. `scripts/verify.sh` fails if the Terraform loses either encryption setting.

## Discord setup

1. Create an application at https://discord.com/developers/applications, then add a Bot.
2. Under Bot, enable the Message Content intent (privileged). Without it the bot exits at startup.
3. Copy the bot token into `discord_bot_tokens` in `infra/terraform.tfvars`.
4. Invite the bot with the scopes `bot` and `applications.commands` and the permissions View Channel, Send Messages, Attach Files and Read Message History. Without `applications.commands` the `/mcp-add` slash command does not appear. A bot invited earlier must be invited again with the new scope. Slash commands can take a short while to show up, and restarting the Discord client helps.
5. Enable Developer Mode in Discord and copy your user ID into `allowed_user_ids`.
6. In a server the bot ignores every message that does not mention it, and ignores every channel until an allow-listed user runs `@bot !enable` in it (see "How the bot listens"). `allowed_guild_ids` and `allowed_channel_ids` are an optional hard limit on where that can happen. They apply to server messages only. Direct messages from allow-listed users are accepted without a mention or `!enable`.

## Slack setup

1. Create a Slack app at https://api.slack.com/apps using `slack-app-manifest.yaml` (Create New App, From a manifest). The manifest enables Socket Mode, the `/mcp-add` command, the required bot scopes and the events `app_mention`, `message.channels`, `message.groups` and `message.im`. It contains no secrets.
2. Install the app in your workspace. Copy the bot user OAuth token (`xoxb-...`) into `slack_bot_tokens`.
3. Under Basic Information, App-Level Tokens, generate a token with the `connections:write` scope (`xapp-...`) and copy it into `slack_app_tokens`. This is not the bot token: Socket Mode needs both.
4. Set the bot entry to `platform = "slack"`, copy allowed member IDs (`U...`) into `allowed_user_ids`, and optionally workspace/team IDs into `allowed_guild_ids` and channel IDs into `allowed_channel_ids`. Slack shows channel IDs at the bottom of the channel details dialog.
5. Invite the bot to each channel where it will be used. Slack does not deliver channel messages to an app that is not in the channel.
6. Mention the bot once in the channel and run `@bot !enable`. A root mention starts a Slack thread; follow-up messages in that thread do not need another mention and continue the same Devin session. Direct messages need no mention or enable.

Socket Mode uses outbound websockets, so the Slack adapter keeps the same no-inbound-network security shape as Discord. Slack slash commands cannot be invoked inside message threads, so run `/mcp-add` from the channel or DM composer.

## Power control

Optional `/power on`, `/power off` and `/power status` control the ECS service's `desiredCount`. This is not EC2 start/stop: the deployment is Fargate. `off` stops the task; EFS and the per-channel state survive. `on` starts exactly one task. Starting more than one task is not supported because two tasks would open two messaging platform connections for the same bot token.

Discord requires the first interaction response within three seconds. The Lambda therefore verifies and authorizes the request, returns Discord's deferred response immediately, invokes itself asynchronously for the ECS operation, and then edits the original interaction response. The slower ECS and Discord API calls do not count against that initial three-second budget.

A separate Discord control application is required. For one Discord application, interactions are delivered either through the Gateway or through an HTTP interactions endpoint, not both. The existing bridge uses the Gateway, so adding an interactions endpoint to it would break `/mcp-add` unless that command were redesigned.

Setup:

1. Create a second application in the Discord developer portal, for example `devin-power-control`. Copy its application ID and public key from General Information. Add a Bot and reset its token only for command registration. Do not enable the Message Content intent; the control application never reads messages.
2. Authorize the application in your guild with the `applications.commands` scope. The `bot` scope is not needed because application commands can be installed independently and every interaction is sent to Lambda. The application cannot read channel messages.
3. Set the variables in `infra/terraform.tfvars`:
   ```hcl
   enable_power_control             = true
   power_control_discord_public_key = "<64 hex characters>"
   power_control_allowed_user_ids   = ["<numeric user id>"]
   power_control_allowed_guild_ids  = ["<numeric guild id>"] # optional but recommended
   ```
   `power_control_allowed_user_ids` is independent of `bots.<key>.allowed_user_ids`: controlling power is a different permission from giving Devin tasks.
4. Run `terraform -chdir=infra apply`.
5. Copy the `power_control_interactions_url` output into the control application's **Interactions Endpoint URL** in the Discord developer portal. Discord verifies the endpoint with a signed Ping interaction.
6. Register the command in the guild. The script prompts for the control bot token without echoing it; alternatively set `DISCORD_CONTROL_BOT_TOKEN` in the environment. The token is used only for this registration call and is not stored in Terraform or AWS:
   ```bash
   python3 scripts/register-power-command.py <application-id> <guild-id>
   ```
   Omit `<guild-id>` for a global command. Guild registration is immediate and preferred; global commands can take time to propagate. The command is restricted to guild contexts either way.
7. Use `/power on`, `/power off` or `/power status`. With one bot the target is implicit. With several bots, `status` reports all of them, while `on` and `off` require the `bot` option, for example `/power off bot:main`. Replies are ephemeral. A single-bot result includes **Turn on**, **Turn off** and **Refresh** buttons. Multi-bot status includes a bot selector; selecting a bot replaces the message with that bot's controls. Component interactions use the same signature verification and user/guild authorization and require no additional command registration.

The endpoint stays available when the Fargate task is stopped because API Gateway and Lambda have no idle compute cost. The Lambda verifies the Discord signature before parsing the interaction, then applies the user and guild allow-lists.

Terraform drift: `/power` changes `desiredCount` outside Terraform. A later `terraform apply` applies `service_desired_count` again and can start or stop the service. When applying while the service should remain off, use `terraform apply -var service_desired_count=0` explicitly.

## How the bot listens
- **Mention required.** In a server or workspace channel the bot only reads messages that start with an @mention of it, for example `@bot !status` or `@bot fix the failing test`. Everything else is ignored, so normal conversation in the channel never reaches Devin. Slack thread replies are the exception described below. Direct messages need no mention.
- **Explicit channels.** A new bot listens nowhere. An allow-listed user runs `@bot !enable` in a channel to include it, and `@bot !disable` to remove it. The list is saved on the bot's EFS volume (`/data/bridge/state.json`) and survives restarts. In a channel that is not enabled the bot answers a mention with a one-line hint, and only `!enable` does anything. Users who are not on the allow-list get no reply anywhere. A thread inherits the enabled state of its parent channel.
- **One repository per channel.** `!enable` creates a folder for the channel under `/data/workspace/channels/<channel-name>-<id>` on the EFS volume, as a new empty git repository (or a clone with `!enable <https-url>`). Devin, `!shell` and queued prompts for that channel run inside that folder, so each channel works on different files. Ask Devin to create the GitHub repository when you want one (`gh repo create` works with your token), then push. Threads use the repository of their parent channel. Direct messages use the default repository from `repo_url`, cloned at start.
- **One Devin session per conversation.** Each enabled channel, thread and direct-message chat has its own Devin session, so context from one conversation does not leak into another. Slack maps every root mention to a thread key, so two requests in the same Slack channel still get separate sessions. The session ID is saved in `state.json` and resumed with `devin --resume <id>`. `!new` forgets the current conversation's session, `!disable` forgets it too, and `!status` shows it. One task at a time runs per bot, so a second channel asking while Devin is busy gets `BUSY:`.
- **Slack thread UX.** In Slack, the bot acknowledges an engaged message with an hourglass reaction, posts `Working on it…` in the new thread, then replaces the reaction with a check mark or cross when done. An unmentioned reply in a thread where the bot participates continues that thread's session. The adapter uses the real channel for allow-list, enablement and repository ownership, and the synthetic `channel:thread` key only for the Devin session.
- **Model.** The model is chosen per bot, not per channel (`!model`).

## Commands

Commands start with `!` and are case-insensitive.

| Command | What it does |
|---|---|
| `!help` | List commands |
| `!model` | Show the current model |
| `!model <slug>` | Switch model, kept across restarts. Only slugs from `devin models list` are accepted |
| `!models [filter]` | List models. Paid ones are marked `PAID` |
| `!enable [repo-url]` | Make the bot listen in this channel. It gets its own repository: a new empty one (`git init`), or a clone when you pass an https URL (a private repo needs `github_tokens`). The bot replies when it is ready |
| `!git-clone <url>` | Download a repository (https URL) into this channel's folder and work on it. It also enables the channel and starts a fresh Devin session. A private repository needs `github_tokens`. It replaces the empty repository `!enable` made, but refuses when the channel already has files or commits, so work is never overwritten: use a new channel for another project. Not available in direct messages |
| `!disable` | Stop listening in this channel and forget its Devin session. The repository folder is kept, `!enable` uses it again. Only allow-listed users can use these two commands |
| `!repo` | Show this channel's repository folder, branch, remote and last commit |
| `!channels` | List the enabled channels |
| `!new` | Next task in this channel starts a fresh Devin session (refused with `BUSY:` while a task runs) |
| `!status` | Busy state, model and session |
| `!doctor` | Run `devin doctor` |
| `!version` | Run `devin version` |
| `!queue <prompt>` | Add a prompt to the queue. It runs after the current task and the answer is posted as a reply to your message. Works with attached images. `!queue` lists the queue, `!queue clear` empties it (max 20 prompts, kept in memory, lost on restart) |
| `!cancel` | Stop the running task and the running `!shell` command |
| `!mcp list`, `!mcp get <name>`, `!mcp add-http <name> <url>`, `!mcp add-stdio <name> -- <command> [args...]`, `!mcp remove\|enable\|disable <name>` | Manage Devin MCP servers that need no secrets (see "MCP servers") |
| `/mcp-add` | Slash command (not a `!` command). Opens a private form to add an MCP server that needs secrets (see "MCP servers") |
| `!shell <command>` | Run a shell command in the repository directory (see "Shell command"). Only listed when enabled |

- Any other message addressed to the bot, including an unknown `!foo`, is sent to Devin as a task.
- Only one task runs at a time. A second plain prompt gets a reply starting with `BUSY:` and a hint to use `!queue`. Queued prompts run in order, each in the session of the channel it came from, and `!cancel` stops only the running one.
- Status: Discord shows the bot as Do Not Disturb with the activity "Working on a task (+N queued)" while Devin works. Slack instead marks each request message with hourglass/check/cross reactions, because Slack apps cannot set a custom per-member presence in the same way.
- Long answers: the bridge caps one inline message at 2000 characters on both platforms. An answer longer than that is split into several messages, cut at newlines when possible. After five messages the rest is attached as `answer.md`. Devin is instructed to keep answers under 1500 characters and write long content into outbox files instead (see `docker/devin-agents.md`), so the split should rarely trigger. Files Devin saves in the outbox are attached to the first message, ten per message.
- Files Devin saves in the outbox (`/data/outbox`) are attached to the reply: top-level regular files up to 8 MiB, at most 10 per message. Larger files are named in the text.
- Images: see "Images" below.
- Model precedence: the Terraform `devin_model` (default `swe-2-1-high`) seeds the model on first start. After `!model <slug>` is used, the saved value in `/data/bridge/state.json` wins over Terraform.
- Some models are paid. Check `!models` before switching, because `!model` warns for paid models but does not block them.

### Shell command

`!shell <command>` runs `bash -c "<command>"` in `/data/workspace/repo` as the container user (uid 1000) inside the Fargate container. It is not an EC2 instance. Quotes, pipes and newlines in the command are passed unchanged, and the combined stdout and stderr is the reply.

- It does not use the Devin lock, so it can run while Devin works. Only one `!shell` command runs at a time, a second one gets `BUSY:`. Concurrent edits of the same files are your responsibility.
- Limits: 120 seconds and 20000 bytes of output, overridable with the bridge environment variables `SHELL_TIMEOUT_SECONDS` (1-3600) and `SHELL_MAX_OUTPUT_BYTES` (1-1000000). The reply ends with `[timed out after Ns]`, `[output truncated at N bytes]` or, for a non-zero exit, `[exit code N]`.
- `!cancel` stops it. The same allow-list as for every other message applies.
- The command inherits the container environment, including the Discord/Slack, Devin and GitHub secrets. The bridge never logs the command text. Use `!shell` only in private channels. If a command dumps the environment (`env`, `printenv`, `/proc/*/environ`), the bot first replies that this is not recommended. The values of the platform bot tokens, `DEVIN_CREDENTIAL`, `GITHUB_TOKEN` and `GH_TOKEN` are replaced by `***` in the output. This masking is a safety net for accidents. It matches those exact values, so a command that encodes, splits or transforms a secret can still reveal it.
- Switch: `bots.<key>.enable_shell_command = false` in `infra/terraform.tfvars` sets `ENABLE_SHELL_COMMAND=false`. The command then answers that it is disabled, runs nothing, is not forwarded to Devin and is absent from `!help`. Values other than `true` or `false` stop the bot at startup.

### Images
- **Messaging platform to Devin:** attach up to 5 images (PNG, JPEG, GIF or WebP, up to 10 MiB each) to a message, with or without text. The bridge downloads them over HTTPS, checks the file content (not the name or the type the sender claims), saves them under generated names in `/data/inbox/<random>/`, and adds their absolute paths to the prompt so Devin opens them with its file tools. The files are deleted when the run ends, and `/data/inbox` is emptied at container start. Skipped attachments (not an image, too large, more than 5, failed download) are listed in a reply. Attachments on `!` commands are ignored. The same allow-list applies. Images are sent to Devin's servers like the rest of the prompt.
- **Devin to the messaging platform:** a global rules file tells Devin to save images (and any other file) in `/data/outbox`. The prompt Devin receives is only `[name] your message`, where `name` is your display name, with no system text added. The rules file is `/data/home/.config/devin/AGENTS.md` on the EFS volume, generated from `docker/devin-agents.md` at every container start (edits to it are lost). Put your own rules in `/data/home/.config/devin/AGENTS.local.md`, or in an `AGENTS.md` inside a channel's repository. They are attached to the reply (see above). Discord's upload limit depends on the server's boost level; Slack file uploads use the workspace's file limits, so a file larger than the platform accepts is not delivered.
- Whether Devin can read an image depends on the selected model. It was checked with `swe-2-1-high` on the Devin CLI version in the image.
## MCP servers
Devin reads MCP servers from its user config. The bridge manages them with the `devin mcp` CLI, as argument lists without a shell. There are two ways to add one:
- Servers without secrets, with text commands:
  - `!mcp add-stdio fetch -- uvx mcp-server-fetch`
  - `!mcp add-stdio files -- pnpm dlx @modelcontextprotocol/server-filesystem /data/workspace/repo`
  - `!mcp add-http docs https://example.com/mcp` (a URL with a query string, fragment or credentials is refused, use `/mcp-add` for it)
  - `!mcp list`, `!mcp get <name>`, `!mcp remove <name>`, `!mcp enable <name>`, `!mcp disable <name>`
- Servers with secrets (API keys, bearer tokens, URLs with a token), with the `/mcp-add` slash command. It opens a form with four fields: name, URL or command (a value starting with `http://` or `https://` is an HTTP server, anything else is a command with arguments for a stdio server), environment (`KEY=VALUE` per line) and HTTP headers (`Name: value` per line). The values go to `devin mcp add -s user` as `--env=KEY=VALUE` and `--header=Name: value`.
Why a form: a secret in a channel message is visible to everyone who can read the channel and stays in its history, and a bot cannot delete a user's message in a direct message, so "post it, then delete it" is not reliable. The form is private to the user, the bridge answers it with ephemeral replies that list environment keys and header names only, and it never logs values. The `!mcp` text commands refuse `-e`, `--env`, `-H` and `--header`. If a `devin mcp add` fails, every submitted value (environment values, header values and the query string and credentials of a URL) is replaced by `***` in the reply. A token that is part of the URL path, for example `https://host/mcp/<token>`, is not detected and can appear in an error reply. The reply is visible only to the person who submitted the form.
- `/mcp-add` applies the same allow-list as messages (users, servers, channels) when the form is opened and again when it is submitted.
- Add, remove, enable and disable work on the user scope. It is stored in `~/.config/devin/mcp_config.json`, which is `/data/home/.config/devin/mcp_config.json` on the EFS volume, so servers survive restarts. `!mcp list` and `!mcp get` run in the repository directory, so they also show servers from the cloned repository.
- A change applies to the next task. Adding a name that exists replaces it.
- `!mcp get` shows environment and header values as `<redacted>` (checked with the Devin CLI version in the image). `!mcp list` and `!mcp get` do print command arguments, so never put a secret in the arguments of a stdio server. Use the environment field.
- While `devin mcp add` runs (a fraction of a second), the values are visible as process arguments inside the container to the same user, ECS Exec operators and `!shell` users. Those can read the config file anyway.
- Servers that only support OAuth (`devin mcp login`) cannot be authorised from the messaging platform, because the login needs a browser.
- stdio servers started with `uvx` or `pnpm dlx` need the runtimes of the default image (see "Tools in the image").
## Tools in the image
The image (linux/arm64) contains `git`, `ripgrep`, `jq`, the GitHub CLI `gh`, and, by default, Node.js (LTS), `pnpm`, `uv` and `uvx`. Every download is pinned to a version and checked with `sha256sum` during the build.

| Build arg | Default | Meaning |
|---|---|---|
| `INSTALL_MCP_RUNTIMES` | `true` | When not `true`, Node.js, pnpm and uv are not installed. `gh` is always installed |
| `NODE_VERSION` | `26.13.1` | Node.js LTS, verified against `SHASUMS256.txt` from nodejs.org |
| `PNPM_VERSION`, `PNPM_SHA256` | `12.23.0`, digest | `pnpm-linux-arm64.tar.gz` from the GitHub release, verified with `PNPM_SHA256` |
| `UV_VERSION` | `0.13.10` | Verified against the `.sha256` file of the release |
| `GH_VERSION` | `2.106.0` | Verified against `gh_<version>_checksums.txt` |

- Slim image without Node.js, pnpm and uv: `docker buildx build --platform linux/arm64 --build-arg INSTALL_MCP_RUNTIMES=false -t devin-bridge:slim .`. `scripts/build-push.sh` builds the default image, so push a slim image by hand.
- Prefer `pnpm dlx <package>` (or `pnpm add -g`) for Node.js tools and `uvx <package>` (or `uv tool install`) for Python tools, for example as the command of a stdio MCP server. `PNPM_HOME` and the `uv tool` bin directory are on the persistent `HOME` (`/data/home`), so global installs survive restarts.
- `npm` and `npx` are kept on purpose. Vendor MCP documentation commonly says `npx -y <package>`, and Devin may run `npm` inside a repository. pnpm is the documented default, not the only option.
- Updating versions: change the build args in the `Dockerfile`. For pnpm, also replace `PNPM_SHA256` with the SHA-256 of `pnpm-linux-arm64.tar.gz` of the new release (`shasum -a 256`). For Node.js, use the newest entry with an LTS name in https://nodejs.org/dist/index.json. Then rebuild and run `scripts/verify.sh --docker`.
- `gh` authentication: when `GITHUB_TOKEN` is set, the entrypoint exports it as `GH_TOKEN` for the bridge and everything it starts, and keeps writing the git credential store for `git`. Nothing is written to the image or the logs. Only github.com is configured.

## IAM permissions of the agent

Three identities are involved:
- Execution role: used by ECS to pull the image from ECR, write CloudWatch Logs and read this bot's secrets. Devin does not use it.
- Task role: what the bridge and Devin can do in AWS. By default it holds only the SSM channel permissions for ECS Exec and access to the bot's own EFS file system. This is the part you can extend per bot.
- Deployer credentials: the identity that runs Terraform (see "What you must provide"). Not available to the bot.

CloudWatch Logs write, ECR pull and SSM channel permissions are already handled. A typical EC2 instance-profile checklist (SSM core, CloudWatch agent, image pull) needs nothing extra on Fargate. No AWS access keys are placed in the container.

Default: no extra permissions. Devin runs with all tools auto-approved and every allow-listed Discord or Slack user can use whatever the task role allows. Recommendation:
- If the agent needs to inspect AWS, add `arn:aws:iam::aws:policy/ReadOnlyAccess`, or a narrower read-only policy through `task_role_inline_policy_json`.
- `ReadOnlyAccess` can read S3 objects, and the Terraform state in the state bucket contains the platform tokens and the Devin credential. When you attach it, also add an inline policy that denies `s3:*` on the state bucket and its objects (an explicit deny overrides the allow). See the example below and in `infra/terraform.tfvars.example`.
- Never attach AdministratorAccess or policies with write, delete or IAM actions.
- Scope inline policies to specific resources when possible.
- Use one bot per trust level.

Example for `infra/terraform.tfvars`:
```hcl
bots = {
  example = {
    repo_url                      = "https://github.com/OWNER/REPO.git"
    allowed_user_ids              = ["123456789012345678"]
    task_role_managed_policy_arns = ["arn:aws:iam::aws:policy/ReadOnlyAccess"]
    task_role_inline_policy_json = <<-EOT
      {"Version":"2012-10-17","Statement":[{"Sid":"DenyTerraformState","Effect":"Deny","Action":"s3:*","Resource":["arn:aws:s3:::STATE-BUCKET","arn:aws:s3:::STATE-BUCKET/*"]}]}
    EOT
  }
}
```
The inline policy is a JSON string (a heredoc), because `.tfvars` files cannot call functions such as `jsonencode()`. `task_role_managed_policy_arns` takes at most 10 policy ARNs. The task role ARNs are in the `task_role_arns` output, so more policies can also be attached outside Terraform.

## Connecting with SSM

ECS Exec uses AWS Systems Manager Session Manager. The operator needs the Session Manager plugin for the aws CLI and the IAM permissions `ecs:ExecuteCommand`, `ecs:ListTasks` and `ecs:DescribeTasks`. The task role already has the SSM channel permissions. There is no SSH and no inbound path.
```bash
CLUSTER=$(terraform -chdir=infra output -raw cluster_name)
TASK=$(aws ecs list-tasks --cluster "$CLUSTER" --service-name devin-bridge-<bot> --query 'taskArns[0]' --output text)
aws ecs execute-command --cluster "$CLUSTER" --task "$TASK" --container bridge --interactive --command "/bin/bash"
```
Replace `devin-bridge` with `name_prefix` if you changed it.

## Existing VPC
By default Terraform creates a new VPC with public subnets and an internet gateway (and, with `enable_nat_gateway = true`, private subnets and a NAT gateway). With `use_existing_vpc = true` it reads the VPC and subnets you name through data blocks and creates no network resources, including no NAT gateway:
```hcl
use_existing_vpc    = true
existing_vpc_id     = "vpc-0123456789abcdef0"
existing_subnet_ids = ["subnet-0123456789abcdef0"] # at most one per availability zone
# assign_public_ip  = true # only if these subnets have no NAT gateway
```
- The subnets must be in that VPC (checked), have at most one subnet per availability zone (EFS allows one mount target per zone), and give the tasks outbound IPv4 access to Discord or Slack, GitHub, ECR, Secrets Manager and the Devin servers.
- Private subnets with a NAT gateway route work as they are. Subnets that route to an internet gateway and have no NAT gateway, such as the default VPC, need `assign_public_ip = true`. The tasks then get a public IPv4 address, but there is still no inbound security group rule and nothing listens on any port.
- The security groups for the tasks and EFS are created in that VPC. `vpc_cidr` and `az_count` are ignored. The `nat_public_ip` output is `null`.
- Changing `use_existing_vpc` after the first apply replaces the network, the security groups and the EFS mount targets, so decide before you deploy.

## Cost

Per bot: one Fargate task (default 1 vCPU, 4 GiB), one EFS file system, secrets and logs. Each task with a public IPv4 address is billed for that address (about 0.005 USD per hour at the time of writing). Only with `enable_nat_gateway = true`: one NAT gateway with an Elastic IP, billed hourly plus per GB, which is then the largest fixed cost. Use `az_count = 1` to reduce subnets. Optional power control adds one HTTP API, one small Lambda function and logs; these are request-billed with no meaningful idle cost.

## Operations

- Logs: `terraform -chdir=infra output -json log_group_names`, then `aws logs tail <group> --follow`. With power control, `terraform -chdir=infra output -raw power_control_log_group_name` gives the Lambda log group.
- Shell: ECS Exec, container name `bridge`, see "Connecting with SSM".
- Updating Devin: Devin is installed when the image is built, so a newer Devin needs an uncached build. Run `docker builder prune -af`, then `AWS_REGION=<region> scripts/build-push.sh <ecr_repository_url> <cluster_name>`. The script pushes the image and forces a new deployment of every service.
- Local checks: `scripts/verify.sh` (add `--docker` to build the image and run `scripts/smoke-test.sh`). No AWS calls.

## E2E tests

### Fully local Slack E2E

`scripts/e2e-slack-local.sh` needs no Slack workspace, tokens, AWS or Devin credits. It starts a fake Slack Web API and Socket Mode websocket in pytest, then runs the unmodified bridge process and real Slack Bolt client against it. A fake Devin CLI records its arguments. The suite covers channel enablement, direct messages, threaded root prompts, unmentioned and broadcast thread follow-ups resuming the correct session, session isolation between two threads, forgetting thread sessions on `!disable`, progress/result reactions, image download and prompt paths (including Slack Connect file placeholders), Slack output escaping, the `/mcp-add` modal round trip, and secret masking. This is the fast regression environment; run it locally with:

```bash
scripts/e2e-slack-local.sh
```

### Real Slack E2E

`scripts/e2e-slack.sh` tests the real Slack integration end to end, with no AWS: it runs the production container image locally and drives it with a second Slack bot over the Web API. It covers Socket Mode, mention delivery, threaded command replies, a real Devin prompt round trip and a real file upload/download round trip. The prompt tests spend real Devin credits.

Setup, once:
1. Create a test Slack workspace or a private test channel.
2. Create the **bridge test app** from `slack-app-manifest.yaml`, install it, invite it to the channel, and copy its `xoxb` and `xapp` tokens. Use a different app than production, so the test never touches real users.
3. Create a small **driver app** in the same workspace. It needs no Socket Mode or events, only a bot token with `chat:write`, `channels:read`, `channels:history` and `files:write` (`groups:read` and `groups:history` too for a private channel). Invite it to the channel. It plays the user: it posts prompts and reads replies.
4. Copy `.env.e2e.example` to `.env.e2e` (git-ignored) and fill in the Slack values.
5. Run `scripts/e2e-slack.sh`. It builds `devin-bridge:local` if missing, starts it with a throwaway `/data`, waits for the Socket Mode connection, runs `pytest tests/e2e/test_slack_bridge.py` and stops the container. Extra arguments are passed to pytest.

How it works: the driver bot is the only principal the bridge accepts (`SLACK_ALLOWED_USER_IDS` includes its Slack user/bot IDs) and the only bot whose messages pass the bot filter (`SLACK_ALLOWED_BOT_IDS`, a test-only hook; Terraform never sets it). Because the bridge ignores bot authors by design, E2E automation with a bot driver is impossible without this hook.

### Real Discord E2E

`scripts/e2e-discord.sh` is the corresponding Discord test. It uses two applications in a private test server: a bridge test bot with the Message Content intent, and a driver bot with no privileged intents. Copy `.env.e2e.example` to `.env.e2e` and fill in the Discord values, then run `scripts/e2e-discord.sh`. It runs `pytest tests/e2e` and skips the Slack tests unless the Slack variables are also set.

Not automatable this way: a real `/mcp-add` slash command invocation and modal submission (Slack and Discord application commands are user interactions; the Slack modal flow is covered by the local fake Slack suite), and the one-time app registration steps. The `/power` Lambda can be tested without a client by Ed25519-signing interaction payloads and posting them to the API Gateway URL.

## Teardown

1. Delete ECR images (the repository has no `force_delete`).
2. `terraform -chdir=infra destroy`.
3. Remove `bootstrap/backend.tf`, run `terraform -chdir=bootstrap init -migrate-state -force-copy`, then `terraform -chdir=bootstrap apply -var force_destroy_state_bucket=true` and `terraform -chdir=bootstrap destroy`.

The commands are in step 11 of `AGENTS.md`.

## Not implemented

An EC2 fallback is not implemented because Fargate is sufficient.

## Not verified

- A real Slack workspace login, Socket Mode delivery and attachment round trip. Automated in `scripts/e2e-slack.sh`; remove this bullet after the first green run. The no-credential transport suite in `scripts/e2e-slack-local.sh` is green.
- A real Discord login and the Message Content intent behaviour, including a real attachment download from the Discord CDN. Automated in `scripts/e2e-discord.sh`; remove this bullet after the first green run.
- Real registration of the `/mcp-add` slash command and a real modal submission in Slack or Discord.
- A real MCP server round trip (an MCP server added with `!mcp` or `/mcp-add` and used by Devin).
- The behaviour of `devin mcp` on the Linux image with the credential file written by the entrypoint.
- A real `terraform apply` of the Slack module environment, secrets and `ENABLE_SHELL_COMMAND` environment variable.
- A real `terraform apply` (IAM policies, EFS access point with IAM auth, ECS Exec, empty env var values in the task definition).
- Cloning a private repository with `GITHUB_TOKEN`.
- `scripts/build-push.sh` against a real ECR.
