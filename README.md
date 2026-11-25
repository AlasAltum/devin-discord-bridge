# Discord to Devin CLI bridge

A template that connects a Discord bot to the Devin CLI. A message from an allow-listed Discord user becomes a Devin task in a clone of your repository, and Devin's answer (plus any files it saves) comes back to the channel. The Python bot and the Devin CLI run in one linux/arm64 Docker image on ECS Fargate, deployed with Terraform. Add a bot by adding an entry to the `bots` map.

For the exact ordered bootstrap commands, see `AGENTS.md`.

## Architecture

```
Discord gateway  <---- outbound only ----  Fargate task (private subnet, no inbound)
                                             |  python -m bridge  +  devin CLI
                                             |-- EFS (per bot): /data = repo clone, state.json, HOME
                                             |-- Secrets Manager: bot token, Devin credential, GitHub token
                                             '-- ECR: image (pulled at start)
Private subnet ---- IPv4 ----> NAT gateway (public subnet) ---> Internet gateway
Private subnet ---- IPv6 ----> egress-only internet gateway
```

The VPC has IPv4 and IPv6. Public subnets route to the internet gateway. Private subnets use a NAT gateway for IPv4 and an egress-only gateway for IPv6. Discord uses an outbound websocket, so nothing listens on any port.

## Security

- Devin runs with all tools auto-approved (`--permission-mode bypass`). Every Discord user in the allow-list has code execution inside the container, with access to the repository, the Devin credential and the GitHub token if set. Only allow-list people you trust like that.
- The allow-list fails closed: an empty or missing `DISCORD_ALLOWED_USER_IDS` stops the bot at startup. Messages from other users are ignored.
- The task role is minimal: ECS Exec channel access and mounting its own EFS file system. Security groups have no ingress rules.
- Do not paste secrets in Discord.
- The Devin credential is the session token `windsurf_api_key` from `~/.local/share/devin/credentials.toml`. There is no standalone API key, and the `WINDSURF_API_KEY` environment variable is not honoured by `devin -p`. The container writes the credential file from `DEVIN_CREDENTIAL`.
- Terraform state contains the secret values. Keep the state bucket private.

## Discord setup

1. Create an application at https://discord.com/developers/applications, then add a Bot.
2. Under Bot, enable the Message Content intent (privileged). Without it the bot exits at startup.
3. Copy the bot token into `discord_bot_tokens` in `infra/terraform.tfvars`.
4. Invite the bot with the scopes `bot` and the permissions View Channel, Send Messages, Attach Files and Read Message History.
5. Enable Developer Mode in Discord and copy your user ID into `allowed_user_ids`.
6. Use one bot per channel, or restrict a bot with `allowed_guild_ids` and `allowed_channel_ids`. The lists apply to server messages only. Direct messages from allow-listed users are accepted.

## Commands

Commands start with `!` and are case-insensitive.

| Command | What it does |
|---|---|
| `!help` | List commands |
| `!model` | Show the current model |
| `!model <slug>` | Switch model, kept across restarts. Only slugs from `devin models list` are accepted |
| `!models [filter]` | List models. Paid ones are marked `PAID` |
| `!new` | Next task starts a fresh Devin session (refused with `BUSY:` while a task runs) |
| `!status` | Busy state, model and session |
| `!doctor` | Run `devin doctor` |
| `!version` | Run `devin version` |
| `!cancel` | Stop the running task |

- Any other message, including an unknown `!foo`, is sent to Devin as a task. Replies longer than 2000 characters are split.
- Only one task runs at a time. A second one gets a reply starting with `BUSY:`.
- Files Devin saves in the outbox (`/data/outbox`) are attached to the reply: top-level regular files up to 8 MiB, at most 10 per message. Larger files are named in the text.
- Model precedence: the Terraform `devin_model` (default `swe-2-1-high`) seeds the model on first start. After `!model <slug>` is used, the saved value in `/data/bridge/state.json` wins over Terraform.
- Some models are paid. Check `!models` before switching, because `!model` warns for paid models but does not block them.

## Cost

Per bot: one Fargate task (default 1 vCPU, 4 GiB), one EFS file system, secrets and logs. Shared: one NAT gateway with an Elastic IP, billed hourly plus per GB, which is usually the largest fixed cost. Use `az_count = 1` to reduce subnets.

## Operations

- Logs: `terraform -chdir=infra output -json log_group_names`, then `aws logs tail <group> --follow --profile <profile> --region <region>`.
- Shell: ECS Exec, container name `bridge`, see step 8 of `AGENTS.md`. It needs the Session Manager plugin.
- Updating Devin: Devin is installed when the image is built, so a newer Devin needs an uncached build. Run `docker builder prune -af`, then `AWS_PROFILE=<profile> AWS_REGION=<region> scripts/build-push.sh <ecr_repository_url> <cluster_name>`. The script pushes the image and forces a new deployment of every service.
- Local checks: `scripts/verify.sh` (add `--docker` to build the image and run `scripts/smoke-test.sh`). No AWS calls.

## Teardown

1. Delete ECR images (the repository has no `force_delete`).
2. `terraform -chdir=infra destroy`.
3. Remove `bootstrap/backend.tf`, run `terraform -chdir=bootstrap init -migrate-state -force-copy`, then `terraform -chdir=bootstrap apply -var force_destroy_state_bucket=true` and `terraform -chdir=bootstrap destroy`.

The commands are in step 11 of `AGENTS.md`.

## Not implemented

An EC2 fallback is not implemented because Fargate is sufficient.

## Not verified

- A real Discord login and the Message Content intent behaviour.
- A real `terraform apply` (IAM policies, EFS access point with IAM auth, ECS Exec, empty env var values in the task definition).
- That Fargate tasks actually receive a dual-stack IPv6 address.
- That `credentials.toml` needs only the `windsurf_api_key` key.
- A real Devin run inside the container, and cloning a private repository with `GITHUB_TOKEN`.
- `scripts/build-push.sh` against a real ECR.
