variable "name" {
  description = "Resource name prefix for the power-control endpoint."
  type        = string

  validation {
    condition     = can(regex("^[a-zA-Z0-9-]{1,60}$", var.name))
    error_message = "name must be 1-60 characters of letters, digits and hyphens."
  }
}

variable "cluster_arn" {
  description = "ARN of the ECS cluster containing the services."
  type        = string
}

variable "services" {
  description = "Services that may be controlled, keyed by bot key."
  type = map(object({
    name = string
    arn  = string
  }))

  validation {
    condition     = length(var.services) > 0
    error_message = "services must contain at least one ECS service."
  }
}

variable "discord_public_key" {
  description = "Hex-encoded Ed25519 public key of the separate Discord control application. Null disables Discord control."
  type        = string
  default     = null

  validation {
    condition     = var.discord_public_key == null || can(regex("^[0-9a-fA-F]{64}$", var.discord_public_key))
    error_message = "discord_public_key must be the 64-character hex public key from the Discord application."
  }

  validation {
    condition     = var.discord_public_key != null || var.slack_signing_secret != null
    error_message = "discord_public_key or slack_signing_secret must be configured."
  }
}

variable "slack_signing_secret" {
  description = "Slack signing secret of the separate ops application. Null disables Slack control."
  type        = string
  sensitive   = true
  default     = null

  validation {
    condition     = var.slack_signing_secret == null || can(regex("^[0-9a-fA-F]{16,128}$", var.slack_signing_secret))
    error_message = "slack_signing_secret must be the hexadecimal signing secret from the Slack application."
  }
}

variable "slack_allowed_user_ids" {
  description = "Slack member IDs allowed to use /power. Required when slack_signing_secret is set."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for id in var.slack_allowed_user_ids : can(regex("^[UW][A-Z0-9]+$", id))])
    error_message = "slack_allowed_user_ids must contain Slack member IDs beginning with U or W."
  }

  validation {
    condition     = var.slack_signing_secret == null || length(var.slack_allowed_user_ids) > 0
    error_message = "slack_allowed_user_ids must be non-empty when slack_signing_secret is set."
  }
}

variable "slack_allowed_team_ids" {
  description = "Optional hard limit of Slack team IDs where /power may be used. Empty allows every workspace for an allowed member."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for id in var.slack_allowed_team_ids : can(regex("^T[A-Z0-9]+$", id))])
    error_message = "slack_allowed_team_ids must contain Slack team IDs beginning with T."
  }
}

variable "allowed_user_ids" {
  description = "Discord user IDs allowed to use /power. Required when discord_public_key is set."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for id in var.allowed_user_ids : can(regex("^[0-9]+$", id))])
    error_message = "allowed_user_ids must contain numeric Discord user IDs."
  }

  validation {
    condition     = var.discord_public_key == null || length(var.allowed_user_ids) > 0
    error_message = "allowed_user_ids must be non-empty when discord_public_key is set."
  }
}

variable "allowed_guild_ids" {
  description = "Optional hard limit of Discord guild IDs where /power may be used. Empty allows every guild for an allowed user."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for id in var.allowed_guild_ids : can(regex("^[0-9]+$", id))])
    error_message = "allowed_guild_ids must be numeric Discord guild IDs."
  }
}

variable "log_retention_days" {
  description = "CloudWatch Logs retention in days."
  type        = number
  default     = 30
}

variable "secret_recovery_window_in_days" {
  description = "Secrets Manager recovery window in days."
  type        = number
  default     = 0
}
