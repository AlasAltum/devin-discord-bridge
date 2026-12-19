variable "aws_region" {
  description = "AWS region to deploy into, for example eu-west-1."
  type        = string
  default     = "us-east-1"

  validation {
    condition     = can(regex("^[a-z]{2}(-[a-z]+)+-[0-9]$", var.aws_region))
    error_message = "aws_region must look like eu-west-1 (REPLACE_ME is not valid)."
  }
}

variable "aws_profile" {
  description = "Optional AWS CLI named profile Terraform uses. Leave null to use the standard AWS credential chain (instance or CI role, SSO session, AWS_* environment variables)."
  type        = string
  default     = null

  validation {
    condition     = var.aws_profile == null || (var.aws_profile != "" && var.aws_profile != "REPLACE_ME")
    error_message = "aws_profile must be null (unset) or a non-empty AWS CLI profile name, not REPLACE_ME."
  }
}

variable "name_prefix" {
  description = "Prefix for every resource name. Also the ECR repository name."
  type        = string
  default     = "devin-bridge"
}

variable "vpc_cidr" {
  description = "IPv4 CIDR of the VPC. Subnets are carved out as /24 blocks."
  type        = string
  default     = "10.173.0.0/16"
}

variable "use_existing_vpc" {
  description = "true: use the VPC and subnets given below (read with data blocks, nothing network-related is created, including no NAT gateway). false: create a new VPC with public and private subnets, an internet gateway and a NAT gateway."
  type        = bool
  default     = false
}

variable "existing_vpc_id" {
  description = "ID of the existing VPC (vpc-...). Required when use_existing_vpc is true."
  type        = string
  default     = null
  validation {
    condition     = var.existing_vpc_id == null || can(regex("^vpc-[0-9a-f]+$", var.existing_vpc_id))
    error_message = "existing_vpc_id must look like vpc-0123456789abcdef0."
  }
  validation {
    condition     = !var.use_existing_vpc || var.existing_vpc_id != null
    error_message = "existing_vpc_id is required when use_existing_vpc is true."
  }
}

variable "existing_subnet_ids" {
  description = "Subnets of the existing VPC the tasks and the EFS mount targets use (one per availability zone is enough). They need outbound internet access: a NAT gateway route, or set assign_public_ip = true in subnets that route to an internet gateway."
  type        = list(string)
  default     = []
  validation {
    condition     = alltrue([for s in var.existing_subnet_ids : can(regex("^subnet-[0-9a-f]+$", s))])
    error_message = "existing_subnet_ids must be subnet IDs like subnet-0123456789abcdef0."
  }
  validation {
    condition     = !var.use_existing_vpc || length(var.existing_subnet_ids) > 0
    error_message = "existing_subnet_ids must list at least one subnet when use_existing_vpc is true."
  }
}

variable "assign_public_ip" {
  description = "Give the tasks a public IPv4 address. Needed only when the existing subnets have an internet gateway route and no NAT gateway (for example the default VPC). Only used when use_existing_vpc is true. Nothing listens on any port, so tasks stay unreachable from the internet."
  type        = bool
  default     = false
}

variable "enable_nat_gateway" {
  description = "false (default): the tasks run in public subnets with a public IPv4 address, no NAT gateway is created and there is no inbound security group rule. true: the tasks run in private subnets and a NAT gateway (about 32 USD a month) carries their outbound traffic. Ignored when use_existing_vpc is true."
  type        = bool
  default     = false
}

variable "az_count" {
  description = "Number of availability zones (one public and one private subnet each). Ignored when use_existing_vpc is true."
  type        = number
  default     = 1

  validation {
    condition     = var.az_count >= 1 && var.az_count <= 3
    error_message = "az_count must be between 1 and 3."
  }
}

variable "image_tag" {
  description = "Tag of the bridge image in the ECR repository."
  type        = string
  default     = "latest"
}

variable "service_desired_count" {
  description = "Tasks per bot. Use 0 for the first apply, before the image is pushed."
  type        = number
  default     = 1
}

variable "log_retention_days" {
  description = "CloudWatch Logs retention in days."
  type        = number
  default     = 30
}

variable "asset_bucket_name" {
  description = "Existing private S3 bucket whose assets are distributed through CloudFront signed URLs. Null disables asset distribution."
  type        = string
  default     = null

  validation {
    condition     = var.asset_bucket_name == null || can(regex("^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$", var.asset_bucket_name))
    error_message = "asset_bucket_name must be a valid S3 bucket name."
  }
}

variable "asset_bucket_region" {
  description = "AWS region of asset_bucket_name. The existing asset bucket can be in a different region from the ECS deployment."
  type        = string
  default     = "us-east-1"

  validation {
    condition     = can(regex("^[a-z]{2}(-[a-z]+)+-[0-9]$", var.asset_bucket_region))
    error_message = "asset_bucket_region must look like us-east-1."
  }
}

variable "cloudfront_assets_signing_public_key_pem" {
  description = "PEM-encoded RSA public key CloudFront uses to verify signed asset URLs. Required when asset_bucket_name is set. This is public, not a secret; the matching private key belongs only in Secrets Manager."
  type        = string
  default     = null

  validation {
    condition = var.asset_bucket_name == null || try(
      startswith(trimspace(var.cloudfront_assets_signing_public_key_pem), "-----BEGIN PUBLIC KEY-----") &&
      endswith(trimspace(var.cloudfront_assets_signing_public_key_pem), "-----END PUBLIC KEY-----"),
      false
    )
    error_message = "cloudfront_assets_signing_public_key_pem must be a PEM public key when asset_bucket_name is set."
  }
}

variable "enable_power_control" {
  description = "Deploy an API Gateway and Lambda endpoint for separate Discord and/or Slack control applications with /power on|off|status."
  type        = bool
  default     = false

  validation {
    condition     = !var.enable_power_control || var.power_control_discord_public_key != null || var.power_control_slack_signing_secret != null
    error_message = "enable_power_control requires power_control_discord_public_key, power_control_slack_signing_secret, or both."
  }
}

variable "power_control_discord_public_key" {
  description = "Hex-encoded Ed25519 public key of the separate Discord control application. Null disables Discord power control. This is a public key, not the bot token."
  type        = string
  default     = null

  validation {
    condition     = var.power_control_discord_public_key == null || can(regex("^[0-9a-fA-F]{64}$", var.power_control_discord_public_key))
    error_message = "power_control_discord_public_key must be the 64-character hex public key from the Discord application."
  }
}

variable "power_control_slack_signing_secret" {
  description = "Slack signing secret of the separate ops application. Null disables Slack power control."
  type        = string
  sensitive   = true
  default     = null

  validation {
    condition     = var.power_control_slack_signing_secret == null || can(regex("^[0-9a-fA-F]{16,128}$", var.power_control_slack_signing_secret))
    error_message = "power_control_slack_signing_secret must be the hexadecimal signing secret from the Slack application."
  }
}

variable "power_control_slack_allowed_user_ids" {
  description = "Slack member IDs allowed to use /power. Required when power_control_slack_signing_secret is set. This is independent of bots.<key>.allowed_user_ids."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for id in var.power_control_slack_allowed_user_ids : can(regex("^[UW][A-Z0-9]+$", id))])
    error_message = "power_control_slack_allowed_user_ids must contain Slack member IDs beginning with U or W."
  }

  validation {
    condition     = !var.enable_power_control || var.power_control_slack_signing_secret == null || length(var.power_control_slack_allowed_user_ids) > 0
    error_message = "power_control_slack_allowed_user_ids must be non-empty when power_control_slack_signing_secret is set."
  }
}

variable "power_control_slack_allowed_team_ids" {
  description = "Optional hard limit of Slack team IDs where /power may be used. Empty allows every workspace for an allowed member."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for id in var.power_control_slack_allowed_team_ids : can(regex("^T[A-Z0-9]+$", id))])
    error_message = "power_control_slack_allowed_team_ids must contain Slack team IDs beginning with T."
  }
}

variable "power_control_allowed_user_ids" {
  description = "Discord user IDs allowed to use /power. Required when power_control_discord_public_key is set. This is independent of bots.<key>.allowed_user_ids."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for id in var.power_control_allowed_user_ids : can(regex("^[0-9]+$", id))])
    error_message = "power_control_allowed_user_ids must be numeric Discord user IDs."
  }

  validation {
    condition     = !var.enable_power_control || var.power_control_discord_public_key == null || length(var.power_control_allowed_user_ids) > 0
    error_message = "power_control_allowed_user_ids must be non-empty when power_control_discord_public_key is set."
  }
}

variable "power_control_allowed_guild_ids" {
  description = "Optional hard limit of Discord guild IDs where /power may be used. Empty allows every guild for an allowed user."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for id in var.power_control_allowed_guild_ids : can(regex("^[0-9]+$", id))])
    error_message = "power_control_allowed_guild_ids must be numeric Discord guild IDs."
  }
}

variable "secret_recovery_window_in_days" {
  description = "Secrets Manager recovery window. 0 deletes immediately so a destroyed bot can be recreated."
  type        = number
  default     = 0
}

variable "devin_credential" {
  description = "Devin credential: the windsurf_api_key value from credentials.toml. Shared by all bots."
  type        = string
  sensitive   = true

  validation {
    condition     = var.devin_credential != "" && var.devin_credential != "REPLACE_ME"
    error_message = "devin_credential must be set to the real credential, not empty or REPLACE_ME."
  }
}

variable "discord_bot_tokens" {
  description = "Discord bot token per bot, keyed by the same keys as var.bots."
  type        = map(string)
  sensitive   = true
  default     = {}

  validation {
    condition = alltrue([
      for k, b in var.bots :
      b.platform != "discord" || (
        contains(keys(var.discord_bot_tokens), k) &&
        lookup(var.discord_bot_tokens, k, "") != "" &&
        lookup(var.discord_bot_tokens, k, "") != "REPLACE_ME"
      )
    ])
    error_message = "discord_bot_tokens needs a real token (not empty or REPLACE_ME) for every Discord key of var.bots."
  }
}

variable "slack_bot_tokens" {
  description = "Slack bot token (xoxb-...) per Slack bot, keyed by the same keys as var.bots."
  type        = map(string)
  sensitive   = true
  default     = {}

  validation {
    condition = alltrue([
      for k, b in var.bots :
      b.platform != "slack" || startswith(lookup(var.slack_bot_tokens, k, ""), "xoxb-")
    ])
    error_message = "slack_bot_tokens needs an xoxb- token for every Slack key of var.bots."
  }
}

variable "slack_app_tokens" {
  description = "Slack app-level token (xapp-...) with connections:write per Slack bot, keyed by the same keys as var.bots."
  type        = map(string)
  sensitive   = true
  default     = {}

  validation {
    condition = alltrue([
      for k, b in var.bots :
      b.platform != "slack" || startswith(lookup(var.slack_app_tokens, k, ""), "xapp-")
    ])
    error_message = "slack_app_tokens needs an xapp- token for every Slack key of var.bots."
  }
}

variable "github_tokens" {
  description = "Optional GitHub token per bot (private repositories or pushing), keyed by the same keys as var.bots."
  type        = map(string)
  sensitive   = true
  default     = {}
}

variable "bots" {
  description = "Bots to deploy, keyed by a short name. Each entry gets its own service, secrets and EFS file system."
  type = map(object({
    platform             = optional(string, "discord")
    repo_url             = string
    allowed_user_ids     = list(string)
    devin_model          = optional(string, "swe-2-1-high")
    allowed_guild_ids    = optional(list(string), [])
    allowed_channel_ids  = optional(list(string), [])
    cpu                  = optional(number, 1024)
    memory               = optional(number, 4096)
    enable_shell_command = optional(bool, false)

    task_role_managed_policy_arns = optional(list(string), [])
    task_role_inline_policy_json  = optional(string)
  }))

  validation {
    condition     = length(var.bots) >= 1
    error_message = "Define at least one bot."
  }

  validation {
    condition     = alltrue([for k in keys(var.bots) : can(regex("^[a-z0-9-]{1,20}$", k))])
    error_message = "Bot keys must be 1-20 characters: lowercase letters, digits and hyphens."
  }

  validation {
    condition = alltrue([
      for b in values(var.bots) :
      startswith(b.repo_url, "https://") && !strcontains(b.repo_url, "@")
    ])
    error_message = "repo_url must start with https:// and must not contain '@' (no embedded credentials; use github_tokens instead)."
  }

  validation {
    condition     = alltrue([for b in values(var.bots) : contains(["discord", "slack"], b.platform)])
    error_message = "platform must be discord or slack."
  }

  validation {
    condition = alltrue([
      for b in values(var.bots) :
      length(b.allowed_user_ids) > 0 && alltrue([
        for id in b.allowed_user_ids :
        can(regex(b.platform == "slack" ? "^[UW][A-Z0-9]+$" : "^[0-9]+$", id))
      ])
    ])
    error_message = "allowed_user_ids must be a non-empty list of numeric Discord user IDs or Slack user IDs starting with U or W."
  }

  validation {
    condition = alltrue([
      for b in values(var.bots) :
      alltrue([
        for id in b.allowed_guild_ids :
        can(regex(b.platform == "slack" ? "^T[A-Z0-9]+$" : "^[0-9]+$", id))
      ])
    ])
    error_message = "allowed_guild_ids must be numeric Discord server IDs or Slack workspace IDs starting with T."
  }

  validation {
    condition = alltrue([
      for b in values(var.bots) :
      alltrue([
        for id in b.allowed_channel_ids :
        can(regex(b.platform == "slack" ? "^[CDG][A-Z0-9]+$" : "^[0-9]+$", id))
      ])
    ])
    error_message = "allowed_channel_ids must be numeric Discord channel IDs or Slack channel IDs starting with C, D or G."
  }

  validation {
    condition = alltrue([
      for b in values(var.bots) :
      length(b.task_role_managed_policy_arns) <= 10 &&
      alltrue([for a in b.task_role_managed_policy_arns : can(regex("^arn:aws[a-z-]*:iam::(aws|[0-9]{12}):policy/.+$", a))])
    ])
    error_message = "task_role_managed_policy_arns must hold at most 10 IAM managed policy ARNs, for example arn:aws:iam::aws:policy/ReadOnlyAccess."
  }

  validation {
    condition = alltrue([
      for b in values(var.bots) :
      b.task_role_inline_policy_json == null || can(jsondecode(b.task_role_inline_policy_json))
    ])
    error_message = "task_role_inline_policy_json must be null or a valid JSON IAM policy document."
  }
}
