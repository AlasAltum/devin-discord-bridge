variable "aws_region" {
  description = "AWS region for the state bucket, for example eu-west-1."
  type        = string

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

variable "state_bucket_name" {
  description = "Globally unique name of the S3 bucket that stores Terraform state."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$", var.state_bucket_name))
    error_message = "state_bucket_name must be 3-63 characters: lowercase letters, digits and hyphens, starting and ending with a letter or digit."
  }
}

variable "force_destroy_state_bucket" {
  description = "Allow terraform destroy to delete the bucket even when it still holds state objects. Set to true only when tearing down."
  type        = bool
  default     = false
}
