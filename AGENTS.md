# AGENTS.md

Template: a Python Discord or Slack bot and the Devin CLI in one linux/arm64 Docker image, run as an ECS Fargate service (public subnets without any inbound rule, outbound only; optional NAT gateway with private subnets) and deployed with Terraform.
Each entry in `bots` (infra) is one chat bot (`platform = "discord"` or `"slack"`), one Fargate service and one EFS volume holding a clone of one repository.
Read `README.md` for architecture, security and commands. This file is the exact bootstrap sequence.

## Prerequisites

- terraform >= 1.10, aws CLI v2, docker with buildx (macOS: `colima start`), Python >= 3.11 (3.13 preferred) and Node.js >= 18 for `scripts/verify.sh`.
- Session Manager plugin for the aws CLI (only for ECS Exec).
- Values the USER supplies, never invented by the agent: AWS region (and an AWS profile name only if a named profile is used), a globally unique state bucket name, the repository URL (https) per bot, platform user IDs, one Discord bot token per Discord bot or one Slack bot token plus one Slack app-level token per Slack bot, the Devin credential, optionally a GitHub token per bot. Optional `/power` control also needs a separate Discord control application (application ID, public key, bot token for one registration call, optional guild ID), a separate Slack ops application (signing secret, allowed Slack member IDs, optional team ID), or both.
- Discord: an application with a bot, the Message Content intent enabled, the bot invited to the server with the scopes `bot` and `applications.commands` (the second one is needed for the `/mcp-add` slash command; see README, "Discord setup").
- Slack: an app with Socket Mode, an app-level token with `connections:write`, the bot scopes and events in README, "Slack setup".
- Devin credential: the value of `windsurf_api_key` in `~/.local/share/devin/credentials.toml`. The USER copies it. Agents must not open that file.

## Secrets rules

- Never print, log, echo or commit a secret. Never paste secrets in Discord or Slack.
- `devin_credential`, `discord_bot_tokens`, `slack_bot_tokens`, `slack_app_tokens`, `github_tokens` and `power_control_slack_signing_secret` go only into `infra/terraform.tfvars` (git-ignored) or the matching `TF_VAR_` environment variables. The Slack ops application bot token is not needed.
- The optional control application's Discord bot token is never put into Terraform files or AWS. `scripts/register-power-command.py` prompts for it, or reads `DISCORD_CONTROL_BOT_TOKEN` for the one registration call.
- The CloudFront asset-signing private key is never put into Terraform files or Terraform state. Only the public key goes in `cloudfront_assets_signing_public_key_pem`; the private key goes directly into the Secrets Manager secret named by `asset_signing_key_secret_arn`.
- `*.tfvars`, `backend.hcl`, `.env*` and `*.tfstate*` are git-ignored. Only `*.example` files are committed.
- Terraform state holds the secret values. The state bucket is private and encrypted; keep it that way.
- Do not print `terraform output -json` of anything other than the non-secret outputs named below.

## Bootstrap, in order

Replace `<region>`, `<bucket>` (and `<profile>` if used) with the user's values. Run from the repository root.
AWS authentication: Terraform and the aws CLI use the standard AWS credential chain. `aws_profile` is optional. With an IAM role on the machine running Terraform (EC2 instance profile, CodeBuild, CI) no profile and no keys are needed. Otherwise run `aws sso login --profile <profile>` and set `aws_profile`, or export `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and `AWS_SESSION_TOKEN`. Never write AWS keys into Terraform files. Export `AWS_REGION=<region>` and `AWS_DEFAULT_REGION=<region>` (and `AWS_PROFILE=<profile>` when a profile is used) so the aws CLI commands below need no flags.

1. Fill the bootstrap variables.
   ```bash
   cp bootstrap/terraform.tfvars.example bootstrap/terraform.tfvars
   # edit: aws_region, state_bucket_name (aws_profile only if a named profile is used)
   ```
2. Create the state bucket (local state).
   ```bash
   terraform -chdir=bootstrap init
   terraform -chdir=bootstrap apply
   ```
3. Move the bootstrap state into the bucket it created.
   ```bash
   cp bootstrap/backend.tf.example bootstrap/backend.tf
   cp bootstrap/backend.hcl.example bootstrap/backend.hcl
   # edit bootstrap/backend.hcl: bucket=<bucket>, region=<region> (uncomment profile only if used)
   terraform -chdir=bootstrap init -migrate-state -backend-config=backend.hcl
   ```
4. Configure infra.
   ```bash
   cp infra/terraform.tfvars.example infra/terraform.tfvars
   # edit: aws_region, devin_credential, platform token maps, bots (see variable table); aws_profile only if used
   # optional /power: enable_power_control plus power_control_discord_public_key,
   # power_control_allowed_user_ids, power_control_allowed_guild_ids and/or
   # power_control_slack_signing_secret, power_control_slack_allowed_user_ids,
   # power_control_slack_allowed_team_ids
   cp infra/backend.hcl.example infra/backend.hcl
   # edit infra/backend.hcl: bucket=<bucket>, region=<region> (uncomment profile only if used)
   terraform -chdir=infra init -backend-config=backend.hcl
   ```
5. First apply with no running tasks (the ECR repository is empty).
   ```bash
   terraform -chdir=infra apply -var service_desired_count=0
   ```
6. Build the arm64 image, push it and roll the services. The image includes Node.js, pnpm, uv and `gh`; `INSTALL_MCP_RUNTIMES=false` (build arg, manual build only) leaves out Node.js, pnpm and uv. See README, "Tools in the image".
   ```bash
   REPO=$(terraform -chdir=infra output -raw ecr_repository_url)
   CLUSTER=$(terraform -chdir=infra output -raw cluster_name)
   AWS_REGION=<region> scripts/build-push.sh "$REPO" "$CLUSTER"
   ```
7. Second apply starts the tasks (`service_desired_count` defaults to 1).
   ```bash
   terraform -chdir=infra apply
   ```
8. Verify.
   ```bash
   terraform -chdir=infra output -json log_group_names     # {"<bot>": "/ecs/devin-bridge-<bot>"}
   aws logs tail /ecs/devin-bridge-<bot> --follow
   ```
   In a Discord or Slack channel mention the bot and enable the channel first: `@bot !enable`. Then `@bot !status` replies with model, session and busy state. In a DM no mention or enable is needed. In Slack first invite the bot with `/invite @bot`.
   Shell into the container (see "Connecting with SSM" below):
   ```bash
   TASK=$(aws ecs list-tasks --cluster "$CLUSTER" --service-name devin-bridge-<bot> \
     --query 'taskArns[0]' --output text)
   aws ecs execute-command --cluster "$CLUSTER" --task "$TASK" --container bridge \
     --interactive --command "/bin/bash"
   ```
   Optional `/power` control (details in README, "Power control"): use a separate Discord control application and/or a separate Slack ops application. After the apply, copy `power_control_interactions_url` into the Discord application's Interactions Endpoint URL and/or the Slack `/power` command Request URL. For Discord, register the guild command (the script prompts for the control bot token):
   ```bash
   terraform -chdir=infra output -raw power_control_interactions_url
   python3 scripts/register-power-command.py <application-id> <guild-id>
   ```
9. Add another bot: add a key to `bots` and the same key to `discord_bot_tokens` for Discord or to both `slack_bot_tokens` and `slack_app_tokens` for Slack (and `github_tokens` if needed) in `infra/terraform.tfvars`, then `terraform -chdir=infra apply`. Each bot needs its own platform application and token(s).
10. Model: `bots.<key>.devin_model` (default `swe-2-1-high`) seeds the model on first start. After `!model <slug>` is used in chat, the value saved on EFS (`/data/bridge/state.json`) wins over the Terraform value. To go back to the Terraform value, delete that file via ECS Exec and restart the service.
11. Tear down, in this order:
    ```bash
    # a) remove images (the ECR repository has no force_delete)
    IDS=$(aws ecr list-images --repository-name devin-bridge --query 'imageIds[*]' --output json)
    aws ecr batch-delete-image --repository-name devin-bridge --image-ids "$IDS"
    # b) destroy infra
    terraform -chdir=infra destroy
    # c) move bootstrap state back to local, then destroy the bucket
    rm bootstrap/backend.tf
    terraform -chdir=bootstrap init -migrate-state -force-copy
    terraform -chdir=bootstrap apply -var force_destroy_state_bucket=true
    terraform -chdir=bootstrap destroy
    ```
    If `name_prefix` was changed, use it instead of `devin-bridge` for the repository name.

## Connecting with SSM

Operators reach the running container with ECS Exec, which uses AWS Systems Manager Session Manager. It needs the Session Manager plugin for the aws CLI and the IAM permission `ecs:ExecuteCommand` (plus `ecs:ListTasks` and `ecs:DescribeTasks`) for the operator. The task role already carries the `ssmmessages:*Channel` permissions. There is no SSH, no open port, no load balancer, no public IP and no inbound security group rule: neither the bridge nor the Devin CLI is reachable from the internet. The bot keeps an outbound websocket connection to the Discord gateway or Slack Socket Mode (it is not an inbound webhook and not HTTP polling).
```bash
CLUSTER=$(terraform -chdir=infra output -raw cluster_name)
TASK=$(aws ecs list-tasks --cluster "$CLUSTER" --service-name devin-bridge-<bot> --query 'taskArns[0]' --output text)
aws ecs execute-command --cluster "$CLUSTER" --task "$TASK" --container bridge --interactive --command "/bin/bash"
```
## Variables

Bootstrap (`bootstrap/variables.tf`):

| Variable | Default | Meaning |
|---|---|---|
| `aws_region` | none | Region of the state bucket |
| `aws_profile` | `null` | Optional AWS CLI named profile; unset uses the standard credential chain |
| `state_bucket_name` | none | Globally unique S3 bucket name |
| `force_destroy_state_bucket` | `false` | Set `true` only when tearing down |

Infra (`infra/variables.tf`):

| Variable | Default | Meaning |
|---|---|---|
| `aws_region` | none | Region to deploy into |
| `aws_profile` | `null` | Optional AWS CLI named profile; unset uses the standard credential chain |
| `name_prefix` | `devin-bridge` | Prefix of all names, also ECR repository and cluster name |
| `vpc_cidr` | `10.173.0.0/16` | VPC IPv4 CIDR (the VPC is IPv4 only) |
| `enable_nat_gateway` | `false` | `false`: tasks in public subnets with a public IPv4 address, no NAT gateway, no inbound rule. `true`: tasks in private subnets behind a NAT gateway (about 32 USD a month) |
| `use_existing_vpc` | `false` | `true`: read an existing VPC and subnets with data blocks and create no network resources (no NAT gateway either) |
| `existing_vpc_id` | `null` | VPC ID (`vpc-...`), required when `use_existing_vpc` is `true` |
| `existing_subnet_ids` | `[]` | Subnet IDs of that VPC for the tasks and EFS mount targets, at least one, at most one per availability zone |
| `assign_public_ip` | `false` | Public IPv4 for the tasks, only for existing subnets that route to an internet gateway and have no NAT gateway |
| `az_count` | `2` | Availability zones (1-3), ignored when `use_existing_vpc` is `true` |
| `image_tag` | `latest` | Image tag deployed |
| `service_desired_count` | `1` | Tasks per bot; `0` for the first apply. `/power` mutates this outside Terraform, so later applies set it again |
| `log_retention_days` | `30` | CloudWatch Logs retention |
| `asset_bucket_name` | `null` | Existing private S3 asset bucket distributed through CloudFront signed URLs; `null` disables asset distribution |
| `asset_bucket_region` | `us-east-1` | Region of `asset_bucket_name`; may differ from `aws_region` |
| `cloudfront_assets_signing_public_key_pem` | `null` | PEM public key CloudFront uses to verify signed asset URLs; required when `asset_bucket_name` is set, not a secret |
| `enable_power_control` | `false` | `true`: deploy the API Gateway + Lambda `/power` controller for separate Discord and/or Slack control applications |
| `power_control_discord_public_key` | `null` | 64-character hex public key of the Discord control application; null disables Discord `/power`, not a secret |
| `power_control_slack_signing_secret` | `null`, sensitive | Signing secret of the Slack ops application; null disables Slack `/power`. Stored in Secrets Manager for Lambda |
| `power_control_slack_allowed_user_ids` | `[]` | Slack member IDs allowed to use `/power`; non-empty when the Slack signing secret is set |
| `power_control_slack_allowed_team_ids` | `[]` | Optional Slack team ID hard limit for `/power` |
| `power_control_allowed_user_ids` | `[]` | Numeric Discord user IDs allowed to use `/power`; non-empty when Discord is configured, independent of `bots.<key>.allowed_user_ids` |
| `power_control_allowed_guild_ids` | `[]` | Optional numeric guild ID hard limit for `/power` |
| `secret_recovery_window_in_days` | `0` | Secrets Manager recovery window |
| `devin_credential` | none, sensitive | `windsurf_api_key` value, shared by all bots |
| `discord_bot_tokens` | `{}`, sensitive | Map: bot key to Discord token; required for entries whose platform is `discord` |
| `slack_bot_tokens` | `{}`, sensitive | Map: bot key to Slack `xoxb-` token; required for entries whose platform is `slack` |
| `slack_app_tokens` | `{}`, sensitive | Map: bot key to Slack `xapp-` app-level token with `connections:write`; required for entries whose platform is `slack` |
| `github_tokens` | `{}`, sensitive | Optional map: bot key to GitHub token |
| `bots` | none | Map of bots, see below |

`bots.<key>` (key: 1-20 chars of `a-z0-9-`): `platform` (`discord`, or `slack`), `repo_url` (https, no `@`), `allowed_user_ids` (list of platform user IDs, non-empty: numeric for Discord, `U...`/`W...` for Slack), `devin_model` (`swe-2-1-high`), `allowed_guild_ids` (`[]`; numeric Discord servers or Slack `T...` workspaces), `allowed_channel_ids` (`[]`; numeric Discord channels or Slack `C...`/`D...`/`G...` channels), `cpu` (`1024`), `memory` (`4096`), `task_role_managed_policy_arns` (`[]`, at most 10 IAM managed policy ARNs attached to the task role), `task_role_inline_policy_json` (`null`, JSON policy document added inline to the task role), `enable_shell_command` (`false`; set `true` explicitly to enable the `!shell` chat command). The two task role settings extend what Devin can do in AWS; the default is nothing extra. See README, "IAM permissions of the agent".

Infra outputs: `ecr_repository_url`, `cluster_name`, `service_names`, `log_group_names`, `task_role_arns`, `private_subnet_ids`, `nat_public_ip`, `power_control_interactions_url`, `power_control_log_group_name`, `asset_distribution_id`, `asset_distribution_domain_name`, `asset_signing_key_pair_id`, `asset_signing_key_secret_arn`. Bootstrap outputs: `state_bucket_name`, `state_bucket_arn`.

Container environment (set by Terraform, read by `docker/entrypoint.sh` and `bridge/config.py`):

The legacy names `DISCORD_ALLOWED_USER_IDS`, `DISCORD_ALLOWED_GUILD_IDS`, `DISCORD_ALLOWED_CHANNEL_IDS` and `DISCORD_ALLOWED_BOT_IDS` are still accepted for compatibility; Terraform uses the neutral names.

| Env var | Required | Source |
|---|---|---|
| `BRIDGE_PLATFORM` | yes, `discord` or `slack` | task definition (`bots.<key>.platform`) |
| `DISCORD_BOT_TOKEN` | Discord bots | Secrets Manager |
| `SLACK_BOT_TOKEN` | Slack bots | Secrets Manager |
| `SLACK_APP_TOKEN` | Slack bots | Secrets Manager |
| `DEVIN_CREDENTIAL` | yes | Secrets Manager |
| `GITHUB_TOKEN` | no | Secrets Manager, only when a token is set. The entrypoint also exports it as `GH_TOKEN` for `gh` |
| `ALLOWED_USER_IDS` | yes, comma-separated platform user IDs | task definition |
| `ALLOWED_WORKSPACE_IDS`, `ALLOWED_CHANNEL_IDS` | no, comma-separated platform IDs | task definition |
| `ALLOWED_BOT_IDS` | no, comma-separated platform bot user IDs, test-only hook for `scripts/e2e-discord.sh` | never set by Terraform |
| `ENABLE_SHELL_COMMAND` | no, `true` or `false`, default `false` | task definition (`bots.<key>.enable_shell_command`) |
| `SHELL_TIMEOUT_SECONDS`, `SHELL_MAX_OUTPUT_BYTES` | no, defaults `120` (1-3600) and `20000` (1-1000000) | bridge only, not set by Terraform |
| `REPO_URL` | yes | task definition |
| `DEVIN_MODEL` | yes | task definition |
| `DATA_DIR` (`/data`), `HOME` (`/data/home`) | yes | image |
| `DEVIN_WORKDIR` | set by the entrypoint (`/data/workspace/repo`) | entrypoint |
| `DEVIN_BIN`, `LOCK_FILE` | no, defaults `devin`, `/tmp/devin-bridge.lock` | tests only |

## Conventions

- Never put AWS access keys in Terraform files, the image, secrets or the container environment. The bot reaches AWS only through its ECS task role.
- Run `scripts/verify.sh` before every commit (`scripts/verify.sh --docker` when `Dockerfile`, `docker/` or `bridge/` changed). It makes no AWS calls.
- MCP and shell: secrets for MCP servers go only through the `/mcp-add` form (private, ephemeral replies), never in `!mcp` or `!shell` commands or any channel message. The EFS encryption guard in `scripts/verify.sh` must keep passing (`encrypted = true`, `transit_encryption = "ENABLED"` in `modules/bot/main.tf`).
- Do not run `terraform apply` or `destroy` from the build machine unless the user says so.
- Updating Devin: see README, "Updating Devin".
- Conventional commit messages. Never push unless asked.
