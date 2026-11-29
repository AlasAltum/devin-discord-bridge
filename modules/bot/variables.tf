variable "name" {
  description = "Resource name prefix for this bot, for example devin-bridge-main."
  type        = string
}

variable "cluster_arn" {
  description = "ARN of the ECS cluster."
  type        = string
}

variable "vpc_id" {
  description = "VPC the bot runs in."
  type        = string
}

variable "assign_public_ip" {
  description = "Give the tasks a public IPv4 address. Only needed in subnets that route to an internet gateway and have no NAT gateway."
  type        = bool
  default     = false
}

variable "private_subnet_ids" {
  description = "Private subnets for the tasks and the EFS mount targets."
  type        = list(string)
}

variable "image" {
  description = "Full image URI of the bridge image (linux/arm64)."
  type        = string
}

variable "desired_count" {
  description = "Number of tasks. Keep at 1: two tasks would open two Discord gateway connections."
  type        = number
}

variable "cpu" {
  description = "Fargate task CPU units."
  type        = number
}

variable "memory" {
  description = "Fargate task memory in MiB."
  type        = number
}

variable "repo_url" {
  description = "HTTPS URL of the repository Devin works in (REPO_URL)."
  type        = string
}

variable "devin_model" {
  description = "Initial Devin model slug (DEVIN_MODEL). Changed later with !model in Discord."
  type        = string
}

variable "allowed_user_ids" {
  description = "Discord user IDs allowed to use the bot."
  type        = list(string)
}

variable "allowed_guild_ids" {
  description = "Discord server IDs the bot answers in. Empty means no restriction."
  type        = list(string)
}

variable "allowed_channel_ids" {
  description = "Discord channel IDs the bot answers in. Empty means no restriction."
  type        = list(string)
}

variable "discord_bot_token" {
  description = "Discord bot token."
  type        = string
  sensitive   = true
}

variable "github_token" {
  description = "Optional GitHub token. Empty string means none."
  type        = string
  sensitive   = true
}

variable "devin_credential" {
  description = "Devin credential (windsurf_api_key value)."
  type        = string
  sensitive   = true
}

variable "log_retention_days" {
  description = "CloudWatch Logs retention in days."
  type        = number
}

variable "secret_recovery_window_in_days" {
  description = "Secrets Manager recovery window in days (0 deletes immediately)."
  type        = number
}

variable "task_role_managed_policy_arns" {
  description = "IAM managed policy ARNs attached to the task role (what Devin and the bridge may do in AWS)."
  type        = list(string)
  default     = []
}

variable "enable_shell_command" {
  description = "Enable the !shell Discord command (becomes ENABLE_SHELL_COMMAND)."
  type        = bool
}

variable "task_role_inline_policy_json" {
  description = "Optional extra inline IAM policy document (JSON) for the task role."
  type        = string
  default     = null
}
