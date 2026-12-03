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
  description = "Hex-encoded Ed25519 public key of the separate Discord control application."
  type        = string

  validation {
    condition     = can(regex("^[0-9a-fA-F]{64}$", var.discord_public_key))
    error_message = "discord_public_key must be the 64-character hex public key from the Discord application."
  }
}

variable "allowed_user_ids" {
  description = "Discord user IDs allowed to use /power."
  type        = list(string)

  validation {
    condition     = length(var.allowed_user_ids) > 0 && alltrue([for id in var.allowed_user_ids : can(regex("^[0-9]+$", id))])
    error_message = "allowed_user_ids must be a non-empty list of numeric Discord user IDs."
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
