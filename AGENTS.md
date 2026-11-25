# AGENTS.md

Template: a Python Discord bot and the Devin CLI in one linux/arm64 Docker image, run as an ECS Fargate service (private subnets, outbound only) and deployed with Terraform.
Each entry in `bots` (infra) is one Discord bot, one Fargate service and one EFS volume holding a clone of one repository.
Read `README.md` for architecture, security and commands. This file is the exact bootstrap sequence.

## Prerequisites

- terraform >= 1.10, aws CLI v2, docker with buildx (macOS: `colima start`), Python >= 3.11 (3.13 preferred) for `scripts/verify.sh`.
- Session Manager plugin for the aws CLI (only for ECS Exec).
- Values the USER supplies, never invented by the agent: AWS profile name, AWS region, a globally unique state bucket name, the repository URL (https) per bot, numeric Discord user IDs, one Discord bot token per bot, the Devin credential, optionally a GitHub token per bot.
- Discord: an application with a bot, the Message Content intent enabled, the bot invited to the server (see README, "Discord setup").
- Devin credential: the value of `windsurf_api_key` in `~/.local/share/devin/credentials.toml`. The USER copies it. Agents must not open that file.

## Secrets rules

- Never print, log, echo or commit a secret. Never paste secrets in Discord.
- `devin_credential`, `discord_bot_tokens` and `github_tokens` go only into `infra/terraform.tfvars` (git-ignored) or the environment variables `TF_VAR_devin_credential`, `TF_VAR_discord_bot_tokens` (JSON map), `TF_VAR_github_tokens`.
- `*.tfvars`, `backend.hcl`, `.env*` and `*.tfstate*` are git-ignored. Only `*.example` files are committed.
- Terraform state holds the secret values. The state bucket is private and encrypted; keep it that way.
- Do not print `terraform output -json` of anything other than the non-secret outputs named below.

## Bootstrap, in order

Replace `<profile>`, `<region>`, `<bucket>` with the user's values. Run from the repository root.

1. Fill the bootstrap variables.
   ```bash
   cp bootstrap/terraform.tfvars.example bootstrap/terraform.tfvars
   # edit: aws_region, aws_profile, state_bucket_name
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
   # edit bootstrap/backend.hcl: bucket=<bucket>, region=<region>, profile=<profile>
   terraform -chdir=bootstrap init -migrate-state -backend-config=backend.hcl
   ```
4. Configure infra.
   ```bash
   cp infra/terraform.tfvars.example infra/terraform.tfvars
   # edit: aws_region, aws_profile, devin_credential, discord_bot_tokens, bots (see variable table)
   cp infra/backend.hcl.example infra/backend.hcl
   # edit infra/backend.hcl: bucket=<bucket>, region=<region>, profile=<profile>
   terraform -chdir=infra init -backend-config=backend.hcl
   ```
5. First apply with no running tasks (the ECR repository is empty).
   ```bash
   terraform -chdir=infra apply -var service_desired_count=0
   ```
6. Build the arm64 image, push it and roll the services.
   ```bash
   REPO=$(terraform -chdir=infra output -raw ecr_repository_url)
   CLUSTER=$(terraform -chdir=infra output -raw cluster_name)
   AWS_PROFILE=<profile> AWS_REGION=<region> scripts/build-push.sh "$REPO" "$CLUSTER"
   ```
7. Second apply starts the tasks (`service_desired_count` defaults to 1).
   ```bash
   terraform -chdir=infra apply
   ```
8. Verify.
   ```bash
   terraform -chdir=infra output -json log_group_names     # {"<bot>": "/ecs/devin-bridge-<bot>"}
   aws logs tail /ecs/devin-bridge-<bot> --follow --profile <profile> --region <region>
   ```
   In an allow-listed Discord channel (or DM) send `!status`; the bot replies with model, session and busy state.
   Shell into the container:
   ```bash
   TASK=$(aws ecs list-tasks --cluster "$CLUSTER" --service-name devin-bridge-<bot> \
     --query 'taskArns[0]' --output text --profile <profile> --region <region>)
   aws ecs execute-command --cluster "$CLUSTER" --task "$TASK" --container bridge \
     --interactive --command "/bin/bash" --profile <profile> --region <region>
   ```
9. Add another bot: add a key to `bots` and the same key to `discord_bot_tokens` (and `github_tokens` if needed) in `infra/terraform.tfvars`, then `terraform -chdir=infra apply`. Each bot needs its own Discord application and token.
10. Model: `bots.<key>.devin_model` (default `swe-2-1-high`) seeds the model on first start. After `!model <slug>` is used in Discord, the value saved on EFS (`/data/bridge/state.json`) wins over the Terraform value. To go back to the Terraform value, delete that file via ECS Exec and restart the service.
11. Tear down, in this order:
    ```bash
    # a) remove images (the ECR repository has no force_delete)
    IDS=$(aws ecr list-images --repository-name devin-bridge --query 'imageIds[*]' --output json --profile <profile> --region <region>)
    aws ecr batch-delete-image --repository-name devin-bridge --image-ids "$IDS" --profile <profile> --region <region>
    # b) destroy infra
    terraform -chdir=infra destroy
    # c) move bootstrap state back to local, then destroy the bucket
    rm bootstrap/backend.tf
    terraform -chdir=bootstrap init -migrate-state -force-copy
    terraform -chdir=bootstrap apply -var force_destroy_state_bucket=true
    terraform -chdir=bootstrap destroy
    ```
    If `name_prefix` was changed, use it instead of `devin-bridge` for the repository name.

## Variables

Bootstrap (`bootstrap/variables.tf`):

| Variable | Default | Meaning |
|---|---|---|
| `aws_region` | none | Region of the state bucket |
| `aws_profile` | none | AWS CLI named profile |
| `state_bucket_name` | none | Globally unique S3 bucket name |
| `force_destroy_state_bucket` | `false` | Set `true` only when tearing down |

Infra (`infra/variables.tf`):

| Variable | Default | Meaning |
|---|---|---|
| `aws_region` | none | Region to deploy into |
| `aws_profile` | none | AWS CLI named profile |
| `name_prefix` | `devin-bridge` | Prefix of all names, also ECR repository and cluster name |
| `vpc_cidr` | `10.20.0.0/16` | VPC IPv4 CIDR (an IPv6 block is assigned by AWS) |
| `az_count` | `2` | Availability zones (1-3) |
| `image_tag` | `latest` | Image tag deployed |
| `service_desired_count` | `1` | Tasks per bot; `0` for the first apply |
| `log_retention_days` | `30` | CloudWatch Logs retention |
| `secret_recovery_window_in_days` | `0` | Secrets Manager recovery window |
| `devin_credential` | none, sensitive | `windsurf_api_key` value, shared by all bots |
| `discord_bot_tokens` | none, sensitive | Map: bot key to Discord token |
| `github_tokens` | `{}`, sensitive | Optional map: bot key to GitHub token |
| `bots` | none | Map of bots, see below |

`bots.<key>` (key: 1-20 chars of `a-z0-9-`): `repo_url` (https, no `@`), `allowed_user_ids` (list of numeric strings, non-empty), `devin_model` (`swe-2-1-high`), `allowed_guild_ids` (`[]`), `allowed_channel_ids` (`[]`), `cpu` (`1024`), `memory` (`4096`).

Infra outputs: `ecr_repository_url`, `cluster_name`, `service_names`, `log_group_names`, `private_subnet_ids`, `nat_public_ip`. Bootstrap outputs: `state_bucket_name`, `state_bucket_arn`.

Container environment (set by Terraform, read by `docker/entrypoint.sh` and `bridge/config.py`):

| Env var | Required | Source |
|---|---|---|
| `DISCORD_BOT_TOKEN` | yes | Secrets Manager |
| `DEVIN_CREDENTIAL` | yes | Secrets Manager |
| `GITHUB_TOKEN` | no | Secrets Manager, only when a token is set |
| `DISCORD_ALLOWED_USER_IDS` | yes, comma-separated digits | task definition |
| `DISCORD_ALLOWED_GUILD_IDS`, `DISCORD_ALLOWED_CHANNEL_IDS` | no, comma-separated digits | task definition |
| `REPO_URL` | yes | task definition |
| `DEVIN_MODEL` | yes | task definition |
| `DATA_DIR` (`/data`), `HOME` (`/data/home`) | yes | image |
| `DEVIN_WORKDIR` | set by the entrypoint (`/data/workspace/repo`) | entrypoint |
| `DEVIN_BIN`, `LOCK_FILE` | no, defaults `devin`, `/tmp/devin-bridge.lock` | tests only |

## Conventions

- Run `scripts/verify.sh` before every commit (`scripts/verify.sh --docker` when `Dockerfile`, `docker/` or `bridge/` changed). It makes no AWS calls.
- Do not run `terraform apply` or `destroy` from the build machine unless the user says so.
- Updating Devin: see README, "Updating Devin".
- Conventional commit messages. Never push unless asked.
