module "bot" {
  source   = "../modules/bot"
  for_each = var.bots

  name               = "${var.name_prefix}-${each.key}"
  cluster_arn        = aws_ecs_cluster.this.arn
  vpc_id             = local.vpc_id
  private_subnet_ids = local.task_subnet_ids
  assign_public_ip   = local.task_public_ip
  image              = "${aws_ecr_repository.this.repository_url}:${var.image_tag}"
  desired_count      = var.service_desired_count
  cpu                = each.value.cpu
  memory             = each.value.memory

  platform            = each.value.platform
  repo_url            = each.value.repo_url
  devin_model         = each.value.devin_model
  allowed_user_ids    = each.value.allowed_user_ids
  allowed_guild_ids   = each.value.allowed_guild_ids
  allowed_channel_ids = each.value.allowed_channel_ids

  task_role_managed_policy_arns = each.value.task_role_managed_policy_arns
  task_role_inline_policy_json  = each.value.task_role_inline_policy_json
  enable_shell_command          = each.value.enable_shell_command

  discord_bot_token = lookup(var.discord_bot_tokens, each.key, "")
  slack_bot_token   = lookup(var.slack_bot_tokens, each.key, "")
  slack_app_token   = lookup(var.slack_app_tokens, each.key, "")
  github_token      = lookup(var.github_tokens, each.key, "")
  devin_credential  = var.devin_credential

  log_retention_days             = var.log_retention_days
  secret_recovery_window_in_days = var.secret_recovery_window_in_days

}
