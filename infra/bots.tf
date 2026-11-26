module "bot" {
  source   = "../modules/bot"
  for_each = var.bots

  name               = "${var.name_prefix}-${each.key}"
  cluster_arn        = aws_ecs_cluster.this.arn
  vpc_id             = aws_vpc.this.id
  private_subnet_ids = aws_subnet.private[*].id
  image              = "${aws_ecr_repository.this.repository_url}:${var.image_tag}"
  desired_count      = var.service_desired_count
  cpu                = each.value.cpu
  memory             = each.value.memory

  repo_url            = each.value.repo_url
  devin_model         = each.value.devin_model
  allowed_user_ids    = each.value.allowed_user_ids
  allowed_guild_ids   = each.value.allowed_guild_ids
  allowed_channel_ids = each.value.allowed_channel_ids

  task_role_managed_policy_arns = each.value.task_role_managed_policy_arns
  task_role_inline_policy_json  = each.value.task_role_inline_policy_json
  enable_shell_command          = each.value.enable_shell_command

  discord_bot_token = var.discord_bot_tokens[each.key]
  github_token      = lookup(var.github_tokens, each.key, "")
  devin_credential  = var.devin_credential

  log_retention_days             = var.log_retention_days
  secret_recovery_window_in_days = var.secret_recovery_window_in_days

  depends_on = [aws_ecs_account_setting_default.dual_stack_ipv6]
}
