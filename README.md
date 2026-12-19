# Discord and Slack to Devin CLI bridge

A template that connects a Discord or Slack bot to the Devin CLI. A message from an allow-listed user becomes a Devin task in a clone of your repository, and Devin's answer (plus any files it saves) comes back to the channel. The Python bot and the Devin CLI run in one linux/arm64 Docker image on ECS Fargate, deployed with Terraform. Add a bot by adding an entry to the `bots` map. Optional, separate Discord and/or Slack control applications can set the Fargate service's `desiredCount` through `/power`.

`AGENTS.md` records the operator conventions, exact teardown sequence and agent-specific bootstrap constraints.

## What you must provide

| Input | Secret? | Where it comes from | Where it goes | If missing |
|---|---|---|---|---|
| Discord bot token (Discord bots) | yes | https://discord.com/developers/applications: New Application, Bot, enable the **Message Content** intent, Reset Token. Invite with scopes `bot` and `applications.commands` (the second one is needed for `/mcp-add`) and permissions View Channel, Send Messages, Attach Files, Read Message History (OAuth2 URL generator) | `discord_bot_tokens` map (key = bot key) in `infra/terraform.tfvars`, or `TF_VAR_discord_bot_tokens` (JSON map). Becomes `DISCORD_BOT_TOKEN` in the container | Discord entries fail validation without it; without the intent the bot exits at startup |
| Slack bot token and app-level token (Slack bots) | yes | https://api.slack.com/apps: create the app, enable Socket Mode, create an app-level token with `connections:write`, configure the bot scopes/events in "Slack setup" and install it. The bot token starts `xoxb-`, the app-level token `xapp-` | `slack_bot_tokens` and `slack_app_tokens` maps (key = bot key), or the matching `TF_VAR_` JSON maps. Become `SLACK_BOT_TOKEN` and `SLACK_APP_TOKEN` | Slack entries fail validation without both; the container checks their prefixes at startup |
| Discord control application (optional) | token: yes, local only; public key: no | A separate application for `/power`. Copy the application ID and public key from General Information, and reset the bot token only to register the command. No Message Content intent. Authorize it in the guild with the `applications.commands` scope; the `bot` scope is not needed because interactions go to Lambda | `enable_power_control`, `power_control_discord_public_key`, `power_control_allowed_user_ids`, optional `power_control_allowed_guild_ids`. The token is never stored by Terraform; `scripts/register-power-command.py` prompts for it | Discord `/power` is not configured |
| Slack ops application (optional) | signing secret: yes; bot token: not used | A separate low-privilege Slack app for `/power`, with Socket Mode off. Copy only its signing secret from Basic Information. The command uses the API Gateway URL and Slack's per-command `response_url` | `power_control_slack_signing_secret`, `power_control_slack_allowed_user_ids`, optional `power_control_slack_allowed_team_ids`. Terraform stores the signing secret in Secrets Manager for Lambda | Slack `/power` is not configured |
| Allowed user IDs | no | Discord: Settings, Advanced, Developer Mode on; right-click your name, Copy User ID. Slack: copy the member ID from the user profile (or `users.info`); user IDs start with `U` or `W` | `bots.<key>.allowed_user_ids`. Optional `allowed_guild_ids` (Discord server IDs, or Slack workspace IDs starting with `T`) and `allowed_channel_ids` (numeric Discord channel IDs, or Slack channel IDs starting with `C`, `D` or `G`). Become `ALLOWED_USER_IDS`, `ALLOWED_WORKSPACE_IDS` and `ALLOWED_CHANNEL_IDS` | Validation fails. An empty allow-list never starts: it fails closed |
| Devin credential | yes | Run `devin auth login` on your machine, then copy the value of `windsurf_api_key` from `~/.local/share/devin/credentials.toml`. There is no standalone API key. Never paste it into Discord or Slack | `devin_credential` in `infra/terraform.tfvars`, or `TF_VAR_devin_credential`. Becomes `DEVIN_CREDENTIAL`, which the entrypoint writes to the credentials file | Validation fails; the container refuses to start without it |
| AWS credentials of whoever runs Terraform | yes (never in files) | Terraform and the aws CLI use the standard AWS credential chain. Supported: an IAM role on the machine running Terraform (EC2 instance profile, CodeBuild, CI) with no profile and no keys; `aws sso login --profile <name>` plus `aws_profile`; or the `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and `AWS_SESSION_TOKEN` environment variables | Required `aws_region`, optional `aws_profile` (default `null`). Access keys are NOT put into Terraform files, NOT stored in the container and NOT needed by the bot at runtime | Terraform fails to authenticate |
| Deployer permissions | n/a | The deployer principal needs VPC/EC2 networking, ECS, ECR, EFS, IAM roles and policies, Secrets Manager, CloudWatch Logs, S3 and, when asset distribution is enabled, CloudFront | n/a | `terraform apply` fails with AccessDenied |
| State bucket name | no | Choose a globally unique name (3-63 characters: lowercase letters, digits, hyphens) | `state_bucket_name` in `bootstrap/terraform.tfvars`, then `bucket` in `bootstrap/backend.hcl` and `infra/backend.hcl` | Validation fails |
| Name prefix, bot key, repository, model | no | Your choice. Bot key: 1-20 characters of `a-z0-9-`. Repository (`repo_url`): the default repository for direct messages, an https URL without `@`. Each server or workspace channel gets its own repository with `!enable` | `name_prefix` (default `devin-bridge`); `bots.<key>.platform` (`discord` or `slack`); `bots.<key>.repo_url`; `bots.<key>.devin_model` (default `swe-2-1-high`). Optional per-bot switch `bots.<key>.enable_shell_command` (default `false`, no secret; becomes `ENABLE_SHELL_COMMAND`) | `repo_url` has no default and fails validation; the container exits if the clone fails |
| GitHub token (optional) | yes | Only for private repositories or pushing; also used by `gh`. A fine-grained token with Contents read (and write, to push) on that repository | `github_tokens` map (key = bot key) or `TF_VAR_github_tokens`. Becomes `GITHUB_TOKEN` | Public repositories work without it |
| Local tools | no | Terraform >= 1.10, AWS CLI v2, Docker with buildx able to build `linux/arm64` (on macOS, `colima start`), Python >= 3.11 and Node.js >= 18 for `scripts/verify.sh`, Session Manager plugin for ECS Exec | n/a | `scripts/verify.sh` reports what is missing |

Secrets in Terraform state: the platform tokens, the Devin credential and the optional Slack power-control signing secret end up in the Terraform state. The state bucket is private, encrypted and versioned. Do not commit `terraform.tfvars` (git ignores it).

## Installation tutorial

Replace `<region>`, `<bucket>` and `<profile>` with your values. If Terraform uses an instance or CI role, omit the profile. The commands below run from the repository root.

### 1. Prepare the machine running Terraform

Install Terraform >= 1.10, AWS CLI v2, Docker with buildx, Python >= 3.11 and Node.js >= 18. On macOS, start the Docker VM with `colima start`. Authenticate AWS through the standard credential chain, for example `aws sso login --profile <profile>`. Export the region so the AWS CLI commands need no repeated flags:

```bash
export AWS_REGION=<region>
export AWS_DEFAULT_REGION=<region>
export AWS_PROFILE=<profile> # only when a named profile is used
```

### 2. Create the Discord or Slack application

Choose one platform per bot (both are supported in one deployment):

- **Discord:** follow "Discord setup" below. You need one application and bot token per Discord bot, the Message Content intent, an invite with the `bot` and `applications.commands` scopes, and the numeric user IDs allowed to use the bot.
- **Slack:** follow "Slack setup" below. You need one Slack app per Slack bot, Socket Mode enabled, a bot token (`xoxb-`), an app-level token with `connections:write` (`xapp-`), and the Slack member IDs (`U...` or `W...`) allowed to use the bot.

Do this before Terraform because the tokens are inputs. Optional `/power` control can be configured now or added later; see "Power control".

### 3. Create and migrate the Terraform state backend

```bash
cp bootstrap/terraform.tfvars.example bootstrap/terraform.tfvars
# Edit aws_region and state_bucket_name; set aws_profile only if a named profile is used.
terraform -chdir=bootstrap init
terraform -chdir=bootstrap apply

cp bootstrap/backend.tf.example bootstrap/backend.tf
cp bootstrap/backend.hcl.example bootstrap/backend.hcl
# Edit bootstrap/backend.hcl: bucket=<bucket>, region=<region> (profile only if used).
terraform -chdir=bootstrap init -migrate-state -backend-config=backend.hcl
```

The state bucket is private, encrypted and versioned. Terraform state contains the secret values, so do not relax those settings.

### 4. Configure the infrastructure

```bash
cp infra/terraform.tfvars.example infra/terraform.tfvars
cp infra/backend.hcl.example infra/backend.hcl
# Edit backend.hcl with the same bucket and region.
```

Edit `infra/terraform.tfvars`. A minimal Discord configuration is:

```hcl
aws_region       = "<region>"
devin_credential = "<windsurf_api_key>"

discord_bot_tokens = {
  main = "<discord bot token>"
}

bots = {
  main = {
    platform         = "discord"
    repo_url         = "https://github.com/<owner>/<repository>.git"
    allowed_user_ids = ["<numeric Discord user id>"]
  }
}
```

A minimal Slack configuration is:

```hcl
aws_region       = "<region>"
devin_credential = "<windsurf_api_key>"

slack_bot_tokens = {
  main = "<xoxb-...>"
}

slack_app_tokens = {
  main = "<xapp-...>"
}

bots = {
  main = {
    platform         = "slack"
    repo_url         = "https://github.com/<owner>/<repository>.git"
    allowed_user_ids = ["<U... member id>"]
  }
}
```

Add `github_tokens` for a private repository or for pushing. Then initialize:

```bash
terraform -chdir=infra init -backend-config=backend.hcl
```

### 5. Deploy, build and start

The first apply creates ECR and the services without starting tasks, because the image does not exist yet:

```bash
terraform -chdir=infra apply -var service_desired_count=0

REPO=$(terraform -chdir=infra output -raw ecr_repository_url)
CLUSTER=$(terraform -chdir=infra output -raw cluster_name)
scripts/build-push.sh "$REPO" "$CLUSTER"

terraform -chdir=infra apply
```

`scripts/build-push.sh` builds the linux/arm64 image, pushes it and forces new service deployments. The second apply starts one task per bot.

### 6. Verify the bridge

```bash
terraform -chdir=infra output -json log_group_names
aws logs tail /ecs/devin-bridge-main --follow
```

For Discord, mention the bot in a server channel and run `@bot !enable`, then `@bot !status`. For Slack, invite it with `/invite @bot`, then run the same two commands. Direct messages from allow-listed users need no mention or `!enable`. A correct `!status` reply shows the model, session state and busy state.

To add another bot later, add a new key to `bots` and the matching token map entries, then run `terraform -chdir=infra apply` and build/push again if the image changed. To control the service power, continue with "Power control".

## Architecture

```
Discord/Slack  <-- outbound websocket --  Fargate task (public subnet, no inbound rule)
                                             |  python -m bridge  +  devin CLI  +  Node.js, pnpm, uv, gh
                                             |-- EFS (per bot): /data = repo clone, state.json, HOME
                                             |-- Secrets Manager: platform token(s), Devin credential, GitHub token
                                             '-- ECR: image (pulled at start)
Task (public IPv4, no inbound rule) ---- IPv4 ----> Internet gateway
(optional, enable_nat_gateway = true: private subnet ---> NAT gateway ---> Internet gateway)

optional power control:
Discord or Slack /power --> API Gateway (public HTTPS) --> Lambda --> ECS UpdateService(desiredCount=0/1)
```

The VPC is IPv4 only, on purpose: GitHub does not accept IPv6 connections, so every outbound connection (GitHub, Discord or Slack, package registries) uses IPv4. By default the tasks run in public subnets and get a public IPv4 address, so they reach the internet through the internet gateway and no NAT gateway is needed. The security group has no inbound rule and nothing listens on a port, so the public address cannot be reached: the connection to Discord or Slack is opened by the bot, never by the chat service. With `enable_nat_gateway = true` the tasks run in private subnets with no public address and a NAT gateway (about 32 USD a month) carries their outbound traffic. The default VPC CIDR is `10.173.0.0/16`, chosen to be unlikely to overlap with other networks; change it with `vpc_cidr`. The bot keeps an outbound websocket connection to the Discord gateway or Slack Socket Mode (it is not an inbound webhook and not HTTP polling). Nothing listens on any port: there is no SSH, no load balancer, no public IP and no inbound security group rule, so neither the bridge nor the Devin CLI is reachable from the internet. Operators connect with ECS Exec (see "Connecting with SSM"). To use an existing VPC instead, set `use_existing_vpc = true`, `existing_vpc_id` and `existing_subnet_ids` (see below).

## Security

- Devin runs with all tools auto-approved (`--permission-mode bypass`). Every chat user in the allow-list has code execution inside the container, with access to the repository, the platform bot tokens, the Devin credential, the GitHub token if set and every IAM permission you add to the task role. Only allow-list people you trust with all of that.
- Enabling a channel makes every bot answer visible to everyone who can read that channel, not only to allow-listed users. Use private channels or set `allowed_channel_ids` when the output can contain private code. Text replies and outbound files are scanned for exact injected or MCP-form secret values and mask them as `***`; this is an accident safety net, not a boundary, because encoded or transformed secrets cannot be detected.
- `!shell` gives allow-listed users a shell in the container with no model in between. It is disabled by default; setting `enable_shell_command = true` is an explicit opt-in. Devin already runs with all tools auto-approved, so leaving it disabled does not remove code execution or access to the injected secrets.
- The allow-list fails closed: an empty or missing `ALLOWED_USER_IDS` stops the bot at startup. Messages from other users are ignored.
- `/power` uses a public API Gateway endpoint because Discord and Slack call it over HTTPS. It is not possible to source-allow-list either provider: they do not publish stable egress IP ranges for application callbacks and cannot send an API Gateway API key header. The Lambda instead verifies Discord's Ed25519 signature or Slack's HMAC-SHA256 signature over the exact raw request body, rejects stale timestamps, and only then checks the platform-specific user and guild/team allow-lists. Discord's public key is not a secret. The Discord control bot token is never given to Lambda or Terraform. Slack's signing secret is stored in Secrets Manager and read only by the Lambda; the Slack ops bot token is not used at all. API Gateway throttles the route. Besides writing logs and reading that one secret, the Lambda role can only describe or update the ECS services of this deployment and invoke itself asynchronously.
- The task role is minimal by default: ECS Exec channel access and mounting its own EFS file system. Anything you add with `task_role_managed_policy_arns` or `task_role_inline_policy_json` is available to every allow-listed user (see "IAM permissions of the agent"). Security groups have no ingress rules.
- Do not paste secrets in Discord or Slack.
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

1. Create an app at https://api.slack.com/apps ("From scratch").
2. Under **Socket Mode**, enable Socket Mode and create an app-level token with the `connections:write` scope. Copy the `xapp-` token into `slack_app_tokens` in `infra/terraform.tfvars`. Use a static `xapp-` token: rotating app-level tokens start with `xoxe.xapp-` and expire after about 12 hours, which this bridge does not refresh.
3. Under **OAuth & Permissions**, add these bot token scopes: `app_mentions:read`, `chat:write`, `commands`, `files:read`, `files:write`, `im:history` and `users:read`. `channels:read` is not needed because the bridge works with channel IDs from events.
4. Under **Event Subscriptions**, enable events and subscribe to the bot events `app_mention` and `message.im`. No public request URL is needed because Socket Mode carries the events. `message.channels` is intentionally not needed: channel messages only reach the bot when they mention it.
5. Under **Interactivity & Shortcuts**, enable interactivity and leave the request URL empty; Socket Mode carries modal submissions. Under **Slash Commands**, create `/mcp-add` if you want the MCP form and leave its request URL empty. Under **App Home**, enable the Messages tab and allow users to send messages from it.
6. Install the app to the workspace and copy the bot token (`xoxb-`) into `slack_bot_tokens` in `infra/terraform.tfvars`.
7. Copy member IDs (`U...` or `W...`) into `allowed_user_ids`. Set `bots.<key>.platform = "slack"` for that bot. In a channel, invite the bot with `/invite @bot`, mention it and run `@bot !enable` (see "How the bot listens"). `allowed_guild_ids` means Slack workspace/team IDs (`T...`) when the bot's platform is Slack. Direct messages from allow-listed users need no mention or `!enable`.

Slack channel mentions in bridge output use Slack's `<#C123>` form. Because the bridge only reacts to mentions, it does not receive broad channel history and does not need `channels:history` or `groups:history`. If Slack denies a file download, reinstall the app after checking `files:read`; new scopes do not apply to an already installed app until it is reinstalled.

## Power control

Optional `/power on`, `/power off` and `/power status` control the ECS service's `desiredCount` for both Discord and Slack bots. This is not EC2 start/stop: the deployment is Fargate. `off` stops the task; EFS and the per-channel state survive. `on` starts exactly one task. Starting more than one task is not supported because two tasks would open two chat connections for the same bot token.

Discord and Slack both require the first slash-command response within three seconds. The Lambda verifies and authorizes the request, acknowledges it immediately, invokes itself asynchronously for the ECS operation, and then posts the delayed result. The slower ECS API call does not count against that initial three-second budget. API Gateway and Lambda have no idle compute cost, so the endpoint remains available while every Fargate task is stopped.

Separate control applications are mandatory. A Discord application cannot use Gateway interactions and an HTTP interactions endpoint for the same commands, while the bridge already uses the Gateway. A Slack app in Socket Mode receives commands through the websocket rather than the command's HTTP Request URL; besides, an off task cannot receive anything to turn itself back on. The power controller therefore uses a separate low-privilege control app on each platform.

The same API Gateway URL can serve Discord, Slack, or both. The Lambda dispatches on the request signature headers. Configure at least one platform.

### Discord power setup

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
   ```bash
   terraform -chdir=infra output -raw power_control_interactions_url
   ```
6. Register the command in the guild. The script prompts for the control bot token without echoing it; alternatively set `DISCORD_CONTROL_BOT_TOKEN` in the environment. The token is used only for this registration call and is not stored in Terraform or AWS:
   ```bash
   python3 scripts/register-power-command.py <application-id> <guild-id>
   ```
   Omit `<guild-id>` for a global command. Guild registration is immediate and preferred; global commands can take time to propagate. The command is restricted to guild contexts either way.
7. Use `/power on`, `/power off` or `/power status`. With one bot the target is implicit. With several bots, `status` reports all of them, while `on` and `off` require the `bot` option, for example `/power off bot:main`. Replies are ephemeral. A single-bot result includes **Turn on**, **Turn off** and **Refresh** buttons. Multi-bot status includes a bot selector; selecting a bot replaces the message with that bot's controls. Component interactions use the same signature verification and user/guild authorization and require no additional command registration.

### Slack power setup

1. Create a separate Slack app at https://api.slack.com/apps, for example `devin-power-ops`. Do not reuse the bridge app and do not enable Socket Mode.
2. From **Basic Information → App Credentials**, copy the **Signing Secret**.
3. Set the variables in `infra/terraform.tfvars`:
   ```hcl
   enable_power_control                   = true
   power_control_slack_signing_secret     = "<signing secret>"
   power_control_slack_allowed_user_ids   = ["<U... member id>"]
   power_control_slack_allowed_team_ids   = ["<T... workspace id>"] # optional but recommended
   ```
   The signing secret is sensitive. Terraform stores it in a Secrets Manager secret that only the Lambda role can read; like the other Terraform inputs, the value is also present in Terraform state. The Slack ops app does not need its bot token in AWS because command responses use Slack's per-command `response_url`.
4. Run `terraform -chdir=infra apply` and copy the `power_control_interactions_url` output.
   ```bash
   terraform -chdir=infra output -raw power_control_interactions_url
   ```
5. In the ops app, open **Slash Commands** and create `/power` with:
   - **Request URL:** the `power_control_interactions_url` output
   - **Short description:** `Control Devin bridge power`
   - **Usage hint:** `[on|off|status] [bot]`
6. Install or reinstall the ops app in the workspace. It needs only the `commands` scope; do not copy its bot token into Terraform.
7. Use `/power status`, `/power on` or `/power off`. With one bot the target is implicit. With several bots, `status` reports all of them, while `on` and `off` require the bot key as a positional argument:
   ```text
   /power off main
   /power on bot=main
   ```
   Both positional forms mean the same thing. Replies are ephemeral. The initial HTTP response is only an empty Slack acknowledgement; the result is posted as a delayed ephemeral response through `response_url`. Slack slash commands cannot be invoked inside message threads; use the channel composer or a direct message.

The endpoint stays available when the Fargate task is stopped because API Gateway and Lambda have no idle compute cost. Discord requests are verified with Discord's Ed25519 signature; Slack requests are verified with Slack's HMAC-SHA256 `X-Slack-Signature`, `X-Slack-Request-Timestamp` and the exact raw request body. Stale timestamps are rejected before parsing. The Lambda then applies the platform-specific user and guild/team allow-lists.

Terraform drift: `/power` changes `desiredCount` outside Terraform. A later `terraform apply` applies `service_desired_count` again and can start or stop the service. When applying while the service should remain off, use `terraform apply -var service_desired_count=0` explicitly.

## Private asset distribution

Setting `asset_bucket_name` distributes an existing private S3 bucket through a new CloudFront distribution. Terraform does not create or import the bucket. It creates Origin Access Control, a bucket policy that lets only that distribution read objects, a trusted key group, and a Secrets Manager secret for the URL-signing private key. It also enforces all four S3 Public Access Block settings on the bucket (`skip_destroy` leaves them enabled during teardown). The cache behavior requires signed URLs and HTTPS only; unsigned object requests are rejected before CloudFront serves either cached or origin content. The managed CachingOptimized cache policy keeps signature query parameters out of the cache key, so different signed URLs for one object still share the cache. Because the distribution uses the default `*.cloudfront.net` certificate, CloudFront forces its viewer security policy to TLS 1.0 regardless of the configured value. Enforcing TLS 1.2 requires a custom domain and an ACM certificate, neither of which this optional configuration currently provisions.

A signed URL is a bearer credential: anyone who possesses it can use it until it expires. It controls who may download, but cannot prevent a recipient from copying or redistributing the downloaded model. Sign URLs only after your application has checked authentication and license entitlement, and keep expiration short. Signed cookies are the better variant when one authorization covers many files.

The public key is not a secret and goes in `infra/terraform.tfvars`. The private key must never go into Terraform state. Generate the pair outside Terraform, for example:
```bash
umask 077
openssl genrsa -out /tmp/cloudfront-assets-signing-private.pem 2048
openssl rsa -in /tmp/cloudfront-assets-signing-private.pem \
  -pubout -out /tmp/cloudfront-assets-signing-public.pem
```
Copy the contents of the public key file into `cloudfront_assets_signing_public_key_pem`, set `asset_bucket_name` and `asset_bucket_region`, then apply. After the apply, store the private key in the created secret and remove the local private key:
```bash
SECRET=$(terraform -chdir=infra output -raw asset_signing_key_secret_arn)
REGION=$(printf '%s' "$SECRET" | cut -d: -f4)
aws secretsmanager put-secret-value --region "$REGION" --secret-id "$SECRET" \
  --secret-string file:///tmp/cloudfront-assets-signing-private.pem
rm /tmp/cloudfront-assets-signing-private.pem /tmp/cloudfront-assets-signing-public.pem
```
Every bot task role receives `secretsmanager:GetSecretValue` only on that signing-key secret while asset distribution is enabled. The application or agent that signs URLs needs the private key from that secret, the `asset_signing_key_pair_id` output and the `asset_distribution_domain_name` output. CloudFront signed URLs support RSA 2048 keys. Rotate the pair by generating a replacement, updating the public key in Terraform, applying, storing the replacement private key and deleting the old local copies; plan the overlap explicitly because replacing the public key invalidates URLs signed by the old key.

## How the bot listens
- **Mention required.** In a server or workspace channel the bot only reads messages that mention it, for example `@bot !status` or `@bot fix the failing test`. Everything else is ignored, so normal conversation in the channel never reaches Devin. Direct messages need no mention.
- **Explicit channels.** A new bot listens nowhere. An allow-listed user runs `@bot !enable` in a channel to include it, and `@bot !disable` to remove it. The list is saved on the bot's EFS volume (`/data/bridge/state.json`) and survives restarts. In a channel that is not enabled the bot answers a mention with a one-line hint, and only `!enable` does anything. Users who are not on the allow-list get no reply anywhere. A thread inherits the enabled state of its parent channel. Slack replies are posted in the thread of the triggering message.
- **One repository per channel.** `!enable` creates a folder for the channel under `/data/workspace/channels/<channel-name>-<id>` on the EFS volume, as a new empty git repository (or a clone with `!enable <https-url>`). Devin, `!shell` and queued prompts for that channel run inside that folder, so each channel works on different files. Ask Devin to create the GitHub repository when you want one (`gh repo create` works with your token), then push. Threads use the repository of their parent channel. Direct messages use the default repository from `repo_url`, cloned at start.
- **One Devin session per channel.** Each enabled channel (and each thread, and each direct-message chat) has its own Devin session. Slack uses a synthetic `channel:thread_ts` key for a thread because Slack thread messages share the parent channel ID, so context from one channel does not leak into another. The session ID is saved in `state.json` and resumed with `devin --resume <id>`. `!new` forgets the current channel's session, `!disable` forgets it too, and `!status` shows it. One task at a time runs per bot, so a second channel asking while Devin is busy gets `BUSY:`.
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
- Discord status: while Devin works (or prompts wait in the queue) the bot shows as Do Not Disturb with the activity "Working on a task (+N queued)" in the server member list. It goes back to online when everything is done. Slack does not expose an equivalent bot presence update.
- Long answers: the bridge keeps the Discord limit of 2000 characters on both platforms for consistent behaviour. An answer longer than that is split into several messages, cut at newlines when possible. After five messages the rest is attached as `answer.md`. Devin is instructed to keep answers under 1500 characters and write long content into outbox files instead (see `docker/devin-agents.md`), so the split should rarely trigger. Files Devin saves in the outbox are attached to the first message, ten per message.
- Files Devin saves in the outbox (`/data/outbox`) are attached to the reply: top-level regular files up to 8 MiB, at most 10 per message. Larger files are named in the text.
- Images: see "Images" below.
- Model precedence: the Terraform `devin_model` (default `swe-2-1-high`) seeds the model on first start. After `!model <slug>` is used, the saved value in `/data/bridge/state.json` wins over Terraform.
- Some models are paid. Check `!models` before switching, because `!model` warns for paid models but does not block them.

### Shell command

`!shell <command>` runs `bash -c "<command>"` in `/data/workspace/repo` as the container user (uid 1000) inside the Fargate container. It is not an EC2 instance. Quotes, pipes and newlines in the command are passed unchanged, and the combined stdout and stderr is the reply.

- It does not use the Devin lock, so it can run while Devin works. Only one `!shell` command runs at a time, a second one gets `BUSY:`. Concurrent edits of the same files are your responsibility.
- Limits: 120 seconds and 20000 bytes of output, overridable with the bridge environment variables `SHELL_TIMEOUT_SECONDS` (1-3600) and `SHELL_MAX_OUTPUT_BYTES` (1-1000000). The reply ends with `[timed out after Ns]`, `[output truncated at N bytes]` or, for a non-zero exit, `[exit code N]`.
- `!cancel` stops it. The same allow-list as for every other message applies.
- The command inherits the container environment, including the platform, Devin and GitHub secrets. The bridge never logs the command text. Use `!shell` only in private channels. If a command dumps the environment (`env`, `printenv`, `/proc/*/environ`), the bot first replies that this is not recommended. The values of `DISCORD_BOT_TOKEN`, `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `DEVIN_CREDENTIAL`, `GITHUB_TOKEN` and `GH_TOKEN` are replaced by `***` in the output. This masking is a safety net for accidents. It matches those exact values in text and outbound files, so a command that encodes, splits or transforms a secret can still reveal it.
- Switch: the command is disabled by default. Set `bots.<key>.enable_shell_command = true` in `infra/terraform.tfvars` only when you accept direct shell access for every allow-listed user. While disabled, the command answers that it is disabled, runs nothing, is not forwarded to Devin and is absent from `!help`. Values other than `true` or `false` stop the bot at startup.

### Images
- **Chat to Devin:** attach up to 5 images (PNG, JPEG, GIF or WebP, up to 10 MiB each) to a message, with or without text. On Discord the bridge downloads them from the CDN; on Slack it downloads each `url_private_download` with the bot token. In both cases it checks the file content (not the name or the type the sender claims), saves them under generated names in `/data/inbox/<random>/`, and adds their absolute paths to the prompt so Devin opens them with its file tools. The files are deleted when the run ends, and `/data/inbox` is emptied at container start. Skipped attachments (not an image, too large, more than 5, failed download) are listed in a reply. Attachments on `!` commands are ignored. The same allow-list applies. Images are sent to Devin's servers like the rest of the prompt.
- **Devin to chat:** a global rules file tells Devin to save images (and any other file) in `/data/outbox`. The prompt Devin receives is only `[name] your message`, where `name` is your display name, with no system text added. The rules file is `/data/home/.config/devin/AGENTS.md` on the EFS volume, generated from `docker/devin-agents.md` at every container start (edits to it are lost). Put your own rules in `/data/home/.config/devin/AGENTS.local.md`, or in an `AGENTS.md` inside a channel's repository. They are attached to the reply (see above). Discord's upload limit depends on the server's boost level. Slack workspace file limits also apply.
- Whether Devin can read an image depends on the selected model. It was checked with `swe-2-1-high` on the Devin CLI version in the image.
## MCP servers
Devin reads MCP servers from its user config. The bridge manages them with the `devin mcp` CLI, as argument lists without a shell. There are two ways to add one:
- Servers without secrets, with text commands:
  - `!mcp add-stdio fetch -- uvx mcp-server-fetch`
  - `!mcp add-stdio files -- pnpm dlx @modelcontextprotocol/server-filesystem /data/workspace/repo`
  - `!mcp add-http docs https://example.com/mcp` (a URL with a query string, fragment or credentials is refused, use `/mcp-add` for it)
  - `!mcp list`, `!mcp get <name>`, `!mcp remove <name>`, `!mcp enable <name>`, `!mcp disable <name>`
- Servers with secrets (API keys, bearer tokens, URLs with a token), with the `/mcp-add` slash command. It opens a form with four fields: name, URL or command (a value starting with `https://` is an HTTP server (`http://` is refused because MCP traffic can contain credentials and private code), anything else is a command with arguments for a stdio server), environment (`KEY=VALUE` per line) and HTTP headers (`Name: value` per line). The values go to `devin mcp add -s user` as `--env=KEY=VALUE` and `--header=Name: value`.
Why a form: a secret in a channel message is visible to everyone who can read the channel and stays in its history, and a bot cannot delete a user's message in a direct message, so "post it, then delete it" is not reliable. The form is private to the user, the bridge answers it with ephemeral replies that list environment keys and header names only, and it never logs values. The `!mcp` text commands refuse `-e`, `--env`, `-H` and `--header`. If a `devin mcp add` fails, every submitted value (environment values, header values and the query string and credentials of a URL) is replaced by `***` in the reply. A token that is part of the URL path, for example `https://host/mcp/<token>`, is not detected and can appear in an error reply. The reply is visible only to the person who submitted the form.
- `/mcp-add` applies the same allow-list as messages (users, servers, channels) when the form is opened and again when it is submitted.
- Add, remove, enable and disable work on the user scope. It is stored in `~/.config/devin/mcp_config.json`, which is `/data/home/.config/devin/mcp_config.json` on the EFS volume, so servers survive restarts. `!mcp list` and `!mcp get` run in the repository directory, so they also show servers from the cloned repository.
- A change applies to the next task. Adding a name that exists replaces it.
- `!mcp get` shows environment and header values as `<redacted>` (checked with the Devin CLI version in the image). `!mcp list` and `!mcp get` do print command arguments, so never put a secret in the arguments of a stdio server. Use the environment field.
- While `devin mcp add` runs (a fraction of a second), the values are visible as process arguments inside the container to the same user, ECS Exec operators and `!shell` users. Those can read the config file anyway.
- Servers that only support OAuth (`devin mcp login`) cannot be authorised from the bridge, because the login needs a browser.
- stdio servers started with `uvx` or `pnpm dlx` need the runtimes of the default image (see "Tools in the image").
## Tools in the image
The image (linux/arm64) contains `git`, `ripgrep`, `jq`, the GitHub CLI `gh`, and, by default, Node.js (LTS), `pnpm`, `uv` and `uvx`. The base image is pinned by digest. Third-party tool downloads are pinned to a version and checked with `sha256sum` during the build; Debian packages come from the signed apt repositories but are not individually version-pinned.

| Build arg | Default | Meaning |
|---|---|---|
| `INSTALL_MCP_RUNTIMES` | `true` | When not `true`, Node.js, pnpm and uv are not installed. `gh` is always installed |
| `NODE_VERSION` | `26.13.1` | Node.js LTS, verified against `SHASUMS256.txt` from nodejs.org |
| `PNPM_VERSION`, `PNPM_SHA256` | `12.23.0`, digest | `pnpm-linux-arm64.tar.gz` from the GitHub release, verified with `PNPM_SHA256` |
| `UV_VERSION` | `0.13.10` | Verified against the `.sha256` file of the release |
| `GH_VERSION` | `2.106.0` | Verified against `gh_<version>_checksums.txt` |
| `DEVIN_VERSION`, `DEVIN_SETUP_SHA256` | `3000.17.20`, digest | Versioned Devin installer, verified with `DEVIN_SETUP_SHA256`; the installer verifies the downloaded CLI bundle |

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

Default: no extra permissions. Devin runs with all tools auto-approved and every allow-listed user can use whatever the task role allows. Recommendation:
- If the agent needs to inspect AWS, add `arn:aws:iam::aws:policy/ReadOnlyAccess`, or a narrower read-only policy through `task_role_inline_policy_json`.
- `ReadOnlyAccess` can read S3 objects, and the Terraform state in the state bucket contains platform tokens and the Devin credential. When you attach it, also add an inline policy that denies `s3:*` on the state bucket and its objects (an explicit deny overrides the allow). See the example below and in `infra/terraform.tfvars.example`.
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
- The subnets must be in that VPC (checked), have at most one subnet per availability zone (EFS allows one mount target per zone), and give the tasks outbound IPv4 access to Discord, GitHub, ECR, Secrets Manager and the Devin servers.
- Private subnets with a NAT gateway route work as they are. Subnets that route to an internet gateway and have no NAT gateway, such as the default VPC, need `assign_public_ip = true`. The tasks then get a public IPv4 address, but there is still no inbound security group rule and nothing listens on any port.
- The security groups for the tasks and EFS are created in that VPC. `vpc_cidr` and `az_count` are ignored. The `nat_public_ip` output is `null`.
- Changing `use_existing_vpc` after the first apply replaces the network, the security groups and the EFS mount targets, so decide before you deploy.

## Cost

Per bot: one Fargate task (default 1 vCPU, 4 GiB), one EFS file system, secrets and logs. Each task with a public IPv4 address is billed for that address (about 0.005 USD per hour at the time of writing). Only with `enable_nat_gateway = true`: one NAT gateway with an Elastic IP, billed hourly plus per GB, which is then the largest fixed cost. Use `az_count = 1` to reduce subnets. Optional power control adds one HTTP API, one small Lambda function and logs; these are request-billed with no meaningful idle cost. Slack power control also adds one Secrets Manager secret with its small fixed monthly charge. Optional asset distribution adds CloudFront request and data-transfer cost plus one secret; there is no meaningful idle cost.

## Operations

- Logs: `terraform -chdir=infra output -json log_group_names`, then `aws logs tail <group> --follow`. With power control, `terraform -chdir=infra output -raw power_control_log_group_name` gives the Lambda log group.
- Shell: ECS Exec, container name `bridge`, see "Connecting with SSM".
- Updating Devin: update `DEVIN_VERSION` and `DEVIN_SETUP_SHA256` in the `Dockerfile` (download the versioned `setup.sh` and run `sha256sum` on it), then build and push with `AWS_REGION=<region> scripts/build-push.sh <ecr_repository_url> <cluster_name>`. The script pushes the image and forces a new deployment of every service.
- Local checks: `scripts/verify.sh` (add `--docker` to build the image and run `scripts/smoke-test.sh`). No AWS calls.

## E2E tests

`scripts/e2e-discord.sh` tests the real Discord integration end to end, with no AWS: it runs the production container image locally and drives it with a second Discord bot over the REST API. It covers the gateway login, the Message Content intent, mention handling, `!enable`/`!status`/`!repo`, a real Devin prompt round trip and a real attachment download from the Discord CDN. The prompt tests spend real Devin credits.

Setup, once:
1. Create a private test Discord server.
2. Create two applications in the Discord developer portal:
   - **bridge test bot**: same setup as the production bot (Bot, Message Content intent, invited with `bot` scope and the usual permissions). Use a different application than production, so the test never touches real users.
   - **driver bot**: no privileged intents. Invite it with the `bot` scope and permissions View Channel, Send Messages, Attach Files, Read Message History. It plays the user: it posts the prompts and reads the replies.
3. Copy `.env.e2e.example` to `.env.e2e` (git-ignored) and fill it in.
4. Run `scripts/e2e-discord.sh`. It builds `devin-bridge:local` if missing, starts it with a throwaway `/data`, waits for the gateway connection, runs `pytest tests/e2e` and stops the container. Extra arguments are passed to pytest.

How it works: the driver bot is the only principal the bridge accepts (`ALLOWED_USER_IDS` is the driver's user id) and the only bot whose messages pass the bot filter (`ALLOWED_BOT_IDS`, a test-only hook; Terraform never sets it). Because the bridge ignores bot authors by design, E2E automation with a bot driver is impossible without this hook. Using a real user token instead would violate the Discord terms of service.

Not automatable this way: the `/mcp-add` slash command and modal (bots cannot use application commands; that path remains manual or unit-tested), and the one-time registration steps in the Discord developer portal. The `/power` Lambda can be tested without a client by Ed25519-signing a Discord interaction payload or HMAC-signing a Slack form payload and posting it to the API Gateway URL.

## Teardown

1. Delete ECR images (the repository has no `force_delete`).
2. `terraform -chdir=infra destroy`.
3. Remove `bootstrap/backend.tf`, run `terraform -chdir=bootstrap init -migrate-state -force-copy`, then `terraform -chdir=bootstrap apply -var force_destroy_state_bucket=true` and `terraform -chdir=bootstrap destroy`.

The commands are in step 11 of `AGENTS.md`.

## Not implemented

An EC2 fallback is not implemented because Fargate is sufficient. The private-asset Terraform creates the CloudFront distribution and signing-key infrastructure, but not the application logic that authenticates users, checks licenses and signs URLs. A custom domain and ACM certificate for enforcing TLS 1.2 on CloudFront viewer connections are also not implemented.

## Not verified

- A real Slack Socket Mode login, workspace installation, mention and direct-message round trip, Slack file download/upload, and a real `/mcp-add` modal submission.
- A real `/power` round trip through API Gateway for Discord or Slack, including the Slack signing-secret read from Secrets Manager and the delayed Slack slash-command response through `response_url`.
- A real Discord login and the Message Content intent behaviour, including a real attachment download from the Discord CDN; `scripts/e2e-discord.sh` automates this path, but a real-service run is environment-dependent and is not part of the local verification.
- Real registration of the `/mcp-add` slash command and a real modal submission in Discord.
- A real MCP server round trip (an MCP server added with `!mcp` or `/mcp-add` and used by Devin).
- The behaviour of `devin mcp` on the Linux image with the credential file written by the entrypoint.
- A real `terraform apply` of the `ENABLE_SHELL_COMMAND` environment variable.
- A real `terraform apply` (IAM policies, EFS access point with IAM auth, ECS Exec, empty env var values in the task definition).
- Cloning a private repository with `GITHUB_TOKEN`.
- `scripts/build-push.sh` against a real ECR.
