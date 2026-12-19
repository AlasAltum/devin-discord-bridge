module "power_control" {
  source = "../modules/power-control"
  count  = var.enable_power_control ? 1 : 0

  name                           = "${var.name_prefix}-power"
  cluster_arn                    = aws_ecs_cluster.this.arn
  discord_public_key             = var.power_control_discord_public_key
  slack_signing_secret           = var.power_control_slack_signing_secret
  slack_allowed_user_ids         = var.power_control_slack_allowed_user_ids
  slack_allowed_team_ids         = var.power_control_slack_allowed_team_ids
  allowed_user_ids               = var.power_control_allowed_user_ids
  allowed_guild_ids              = var.power_control_allowed_guild_ids
  log_retention_days             = var.log_retention_days
  secret_recovery_window_in_days = var.secret_recovery_window_in_days

  services = {
    for key, bot in module.bot : key => {
      name = bot.service_name
      arn  = bot.service_arn
    }
  }
}
