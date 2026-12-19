#!/usr/bin/env bash
# Local verification, no AWS calls. Usage: scripts/verify.sh [--docker]
# --docker also builds the linux/arm64 image (default and slim, INSTALL_MCP_RUNTIMES=false)
# and runs scripts/smoke-test.sh on both.
# Python interpreter: ${PYTHON:-python3.13} (must be >= 3.11).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

docker_checks=false
case "${1:-}" in
  "") ;;
  --docker) docker_checks=true ;;
  *) echo "usage: $0 [--docker]" >&2; exit 2 ;;
esac

py="${PYTHON:-python3.13}"
command -v "$py" >/dev/null || { echo "ERROR: Python interpreter '$py' not found. Install Python >= 3.11 or set PYTHON=<path>." >&2; exit 1; }
"$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
  || { echo "ERROR: '$py' is older than Python 3.11. Set PYTHON=<path to python >= 3.11>." >&2; exit 1; }
command -v terraform >/dev/null || { echo "ERROR: terraform not found." >&2; exit 1; }
command -v node >/dev/null || { echo "ERROR: node not found. Install Node.js >= 18 for the power-control Lambda tests." >&2; exit 1; }
node -e 'process.exit(Number(process.versions.node.split(".")[0]) >= 18 ? 0 : 1)' \
  || { echo "ERROR: Node.js >= 18 is required for the power-control Lambda tests." >&2; exit 1; }

[[ -d .venv ]] || "$py" -m venv .venv
.venv/bin/pip install -q -r requirements-dev.txt

echo "== pytest"
.venv/bin/python -m pytest -q
echo "== entrypoint tests"
bash tests/test_entrypoint.sh
echo "== power-control Lambda tests"
node --test tests/power-control.test.mjs
echo "== EFS encryption guard"
grep -q 'encrypted *= *true' modules/bot/main.tf \
  || { echo "ERROR: modules/bot/main.tf lost 'encrypted = true' on the EFS file system." >&2; exit 1; }
grep -q 'transit_encryption *= *"ENABLED"' modules/bot/main.tf \
  || { echo "ERROR: modules/bot/main.tf lost 'transit_encryption = \"ENABLED\"' on the EFS volume." >&2; exit 1; }
echo "== terraform fmt"
# Check the committed .tf files only: a local terraform.tfvars is the user's own file.
find bootstrap infra modules -name '*.tf' -not -path '*/.terraform/*' -print0 | xargs -0 terraform fmt -check
echo "== no IPv6 in Terraform (GitHub is IPv4 only)"
if grep -rniE 'ipv6|egress_only|::/0' --include='*.tf' bootstrap infra modules; then
  echo "ERROR: Terraform must stay IPv4 only." >&2
  exit 1
fi
tfcheck=$(mktemp -d)
trap 'rm -rf "$tfcheck"; [[ -z "${vdir:-}" ]] || rm -rf "$vdir"' EXIT
mkdir "$tfcheck/bootstrap" "$tfcheck/infra"
cp bootstrap/*.tf "$tfcheck/bootstrap/"
cp infra/*.tf "$tfcheck/infra/"
cp -R modules "$tfcheck/"
for lock in bootstrap/.terraform.lock.hcl infra/.terraform.lock.hcl; do
  [[ ! -f "$lock" ]] || cp "$lock" "$tfcheck/$lock"
done
power_key=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef # gitleaks:allow
slack_power_secret=abcdef0123456789abcdef0123456789 # gitleaks:allow
for root in bootstrap infra; do
  echo "== terraform validate ($root)"
  terraform -chdir="$tfcheck/$root" init -backend=false -input=false >/dev/null
  terraform -chdir="$tfcheck/$root" validate
done
echo "== terraform validate (infra, power control enabled)"
env TF_VAR_aws_region=eu-west-1 TF_VAR_devin_credential=x \
  'TF_VAR_discord_bot_tokens={"a":"t"}' \
  'TF_VAR_bots={"a":{"repo_url":"https://github.com/o/r.git","allowed_user_ids":["1"]}}' \
  TF_VAR_enable_power_control=true TF_VAR_power_control_discord_public_key="$power_key" \
  'TF_VAR_power_control_allowed_user_ids=["1"]' 'TF_VAR_power_control_allowed_guild_ids=["2"]' \
  TF_VAR_power_control_slack_signing_secret="$slack_power_secret" \
  'TF_VAR_power_control_slack_allowed_user_ids=["U123"]' 'TF_VAR_power_control_slack_allowed_team_ids=["T123"]' \
  terraform -chdir="$tfcheck/infra" validate
echo "== terraform validate (infra, Slack-only power control)"
env TF_VAR_aws_region=eu-west-1 TF_VAR_devin_credential=x \
  'TF_VAR_slack_bot_tokens={"s":"xoxb-test"}' 'TF_VAR_slack_app_tokens={"s":"xapp-test"}' \
  'TF_VAR_bots={"s":{"platform":"slack","repo_url":"https://github.com/o/r.git","allowed_user_ids":["U123"]}}' \
  TF_VAR_enable_power_control=true TF_VAR_power_control_slack_signing_secret="$slack_power_secret" \
  'TF_VAR_power_control_slack_allowed_user_ids=["U123"]' \
  terraform -chdir="$tfcheck/infra" validate
echo "== terraform validate (infra, Slack bot)"
env TF_VAR_aws_region=eu-west-1 TF_VAR_devin_credential=x \
  'TF_VAR_slack_bot_tokens={"s":"xoxb-test"}' 'TF_VAR_slack_app_tokens={"s":"xapp-test"}' \
  'TF_VAR_bots={"s":{"platform":"slack","repo_url":"https://github.com/o/r.git","allowed_user_ids":["U123"],"allowed_guild_ids":["T123"],"allowed_channel_ids":["C123"]}}' \
  terraform -chdir="$tfcheck/infra" validate
echo "== terraform variable validation (infra/variables.tf, no AWS calls)"
vdir=$(mktemp -d)
cp infra/variables.tf "$vdir/"
tf_var_check() { # tf_var_check <ok|fail> <bots json> [aws_profile]
  local want="$1" out
  local -a vars=(TF_VAR_aws_region=eu-west-1 TF_VAR_devin_credential=x
    'TF_VAR_discord_bot_tokens={"a":"t"}' 'TF_VAR_slack_bot_tokens={"s":"xoxb-t"}' 'TF_VAR_slack_app_tokens={"s":"xapp-t"}' "TF_VAR_bots=$2")
  if (($# >= 3)); then vars+=("TF_VAR_aws_profile=$3"); fi
  # A validation failure reports "Invalid value for variable", a type error "Invalid value for input variable".
  # terraform console exits 0 even when a variable validation fails, so read its output.
  out=$(echo 'keys(var.bots)' | env "${vars[@]}" terraform -chdir="$vdir" console 2>&1 || true)
  if [[ "$want" == ok && "$out" == *"Error:"* ]] || [[ "$want" == fail && "$out" != *"Invalid value for"* ]]; then
    echo "ERROR: variable validation: expected $want for: $2 ${3:+(profile '$3')}" >&2
    echo "$out" >&2
    exit 1
  fi
}
base='"repo_url":"https://github.com/o/r.git","allowed_user_ids":["1"]'
arn='arn:aws:iam::aws:policy/ReadOnlyAccess'
tf_var_check ok "{\"a\":{$base}}"
tf_var_check ok "{\"a\":{$base,\"task_role_managed_policy_arns\":[\"$arn\"],\"task_role_inline_policy_json\":\"{}\"}}"
tf_var_check fail "{\"a\":{$base,\"task_role_managed_policy_arns\":[\"not-an-arn\"]}}"
eleven=""
for i in {1..11}; do eleven+="\"arn:aws:iam::aws:policy/P$i\","; done
tf_var_check fail "{\"a\":{$base,\"task_role_managed_policy_arns\":[${eleven%,}]}}"
tf_var_check fail "{\"a\":{$base,\"task_role_inline_policy_json\":\"{oops\"}}"
tf_var_check ok "{\"a\":{$base,\"enable_shell_command\":false}}"
tf_var_check fail "{\"a\":{$base,\"enable_shell_command\":\"maybe\"}}"
tf_var_check ok "{\"a\":{$base}}" "some-profile"
tf_var_check fail "{\"a\":{$base}}" ""
slackbase='"platform":"slack","repo_url":"https://github.com/o/r.git","allowed_user_ids":["U123"]'
tf_var_check ok "{\"s\":{$slackbase}}"
tf_var_check ok "{\"s\":{$slackbase,\"allowed_guild_ids\":[\"T123\"],\"allowed_channel_ids\":[\"C123\"]}}"
tf_var_check fail "{\"s\":{\"platform\":\"teams\",\"repo_url\":\"https://github.com/o/r.git\",\"allowed_user_ids\":[\"U123\"]}}"
tf_var_check fail "{\"s\":{\"platform\":\"slack\",\"repo_url\":\"https://github.com/o/r.git\",\"allowed_user_ids\":[\"123\"]}}"
tf_var_check fail "{\"s\":{$slackbase,\"allowed_guild_ids\":[\"C123\"]}}"
tf_var_check fail "{\"s\":{$slackbase,\"allowed_channel_ids\":[\"T123\"]}}"
# A tfvars file cannot call jsonencode(); the documented heredoc form must pass the JSON validation.
cat >"$vdir/heredoc.tfvars" <<'TFVARS'
aws_region         = "eu-west-1"
devin_credential   = "x"
discord_bot_tokens = { a = "t" }
bots = {
  a = {
    repo_url                      = "https://github.com/o/r.git"
    allowed_user_ids              = ["1"]
    task_role_managed_policy_arns = ["arn:aws:iam::aws:policy/ReadOnlyAccess"]
    task_role_inline_policy_json  = <<-EOT
      {"Version":"2012-10-17","Statement":[{"Effect":"Deny","Action":"s3:*","Resource":["arn:aws:s3:::b","arn:aws:s3:::b/*"]}]}
    EOT
  }
}
TFVARS
out=$(echo 'keys(var.bots)' | terraform -chdir="$vdir" console -var-file="$vdir/heredoc.tfvars" 2>&1 || true)
if [[ "$out" == *"Error:"* ]]; then echo "ERROR: heredoc tfvars example rejected" >&2; echo "$out" >&2; exit 1; fi
# Extra variables: existing VPC inputs and power-control inputs.
extra_var_check() { # extra_var_check <ok|fail> VAR=value...
  local want="$1" out; shift
  out=$(echo 'keys(var.bots)' | env TF_VAR_aws_region=eu-west-1 TF_VAR_devin_credential=x \
    'TF_VAR_discord_bot_tokens={"a":"t"}' "TF_VAR_bots={\"a\":{$base}}" "$@" terraform -chdir="$vdir" console 2>&1 || true)
  if [[ "$want" == ok && "$out" == *"Error:"* ]] || [[ "$want" == fail && "$out" != *"Invalid value for"* ]]; then
    echo "ERROR: extra variable validation: expected $want for: $*" >&2; echo "$out" >&2; exit 1
  fi
}
extra_var_check ok TF_VAR_use_existing_vpc=false
extra_var_check ok TF_VAR_use_existing_vpc=true TF_VAR_existing_vpc_id=vpc-0abc123 'TF_VAR_existing_subnet_ids=["subnet-0abc123"]'
extra_var_check fail TF_VAR_use_existing_vpc=true
extra_var_check fail TF_VAR_use_existing_vpc=true TF_VAR_existing_vpc_id=vpc-0abc123
extra_var_check fail TF_VAR_use_existing_vpc=true TF_VAR_existing_vpc_id=not-a-vpc 'TF_VAR_existing_subnet_ids=["subnet-0abc123"]'
extra_var_check fail TF_VAR_use_existing_vpc=true TF_VAR_existing_vpc_id=vpc-0abc123 'TF_VAR_existing_subnet_ids=["nope"]'
extra_var_check ok TF_VAR_enable_power_control=true TF_VAR_power_control_discord_public_key="$power_key" 'TF_VAR_power_control_allowed_user_ids=["1"]'
extra_var_check fail TF_VAR_enable_power_control=true 'TF_VAR_power_control_allowed_user_ids=["1"]'
extra_var_check fail TF_VAR_enable_power_control=true TF_VAR_power_control_discord_public_key="$power_key"
extra_var_check fail TF_VAR_enable_power_control=true TF_VAR_power_control_discord_public_key=bad 'TF_VAR_power_control_allowed_user_ids=["1"]'
extra_var_check ok TF_VAR_enable_power_control=true TF_VAR_power_control_slack_signing_secret="$slack_power_secret" 'TF_VAR_power_control_slack_allowed_user_ids=["U123"]' 'TF_VAR_power_control_slack_allowed_team_ids=["T123"]'
extra_var_check fail TF_VAR_enable_power_control=true TF_VAR_power_control_slack_signing_secret="$slack_power_secret"
extra_var_check fail TF_VAR_enable_power_control=true TF_VAR_power_control_slack_signing_secret=bad-secret 'TF_VAR_power_control_slack_allowed_user_ids=["U123"]'
extra_var_check fail TF_VAR_enable_power_control=true TF_VAR_power_control_slack_signing_secret="$slack_power_secret" 'TF_VAR_power_control_slack_allowed_user_ids=["123"]'
extra_var_check fail TF_VAR_enable_power_control=true TF_VAR_power_control_slack_signing_secret="$slack_power_secret" 'TF_VAR_power_control_slack_allowed_user_ids=["U123"]' 'TF_VAR_power_control_slack_allowed_team_ids=["C123"]'
extra_var_check fail TF_VAR_power_control_allowed_guild_ids='["not-a-number"]'
echo "== bash -n"
bash -n scripts/*.sh docker/entrypoint.sh

if $docker_checks; then
  docker info >/dev/null 2>&1 || { echo "ERROR: Docker daemon not running. On macOS try: colima start" >&2; exit 1; }
  echo "== docker build (linux/arm64)"
  docker buildx build --platform linux/arm64 --load -t devin-bridge:local .
  echo "== smoke test"
  scripts/smoke-test.sh devin-bridge:local
  echo "== docker build slim (INSTALL_MCP_RUNTIMES=false)"
  docker buildx build --platform linux/arm64 --load --build-arg INSTALL_MCP_RUNTIMES=false -t devin-bridge:local-slim .
  echo "== smoke test slim"
  scripts/smoke-test.sh devin-bridge:local-slim --no-mcp-runtimes
fi

echo "PASS"
