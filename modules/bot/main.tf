data "aws_region" "current" {}

locals {
  # Only a boolean is derived from the token, so it is safe to use in count.
  has_github_token = nonsensitive(var.github_token != "")
}

# ---------------------------------------------------------------- secrets

resource "aws_secretsmanager_secret" "discord" {
  count = var.platform == "discord" ? 1 : 0

  name                    = "${var.name}/discord-bot-token"
  recovery_window_in_days = var.secret_recovery_window_in_days
}

resource "aws_secretsmanager_secret_version" "discord" {
  count = var.platform == "discord" ? 1 : 0

  secret_id     = aws_secretsmanager_secret.discord[0].id
  secret_string = var.discord_bot_token
}

resource "aws_secretsmanager_secret" "slack_bot" {
  count = var.platform == "slack" ? 1 : 0

  name                    = "${var.name}/slack-bot-token"
  recovery_window_in_days = var.secret_recovery_window_in_days
}

resource "aws_secretsmanager_secret_version" "slack_bot" {
  count = var.platform == "slack" ? 1 : 0

  secret_id     = aws_secretsmanager_secret.slack_bot[0].id
  secret_string = var.slack_bot_token
}

resource "aws_secretsmanager_secret" "slack_app" {
  count = var.platform == "slack" ? 1 : 0

  name                    = "${var.name}/slack-app-token"
  recovery_window_in_days = var.secret_recovery_window_in_days
}

resource "aws_secretsmanager_secret_version" "slack_app" {
  count = var.platform == "slack" ? 1 : 0

  secret_id     = aws_secretsmanager_secret.slack_app[0].id
  secret_string = var.slack_app_token
}

resource "aws_secretsmanager_secret" "devin" {
  name                    = "${var.name}/devin-credential"
  recovery_window_in_days = var.secret_recovery_window_in_days
}

resource "aws_secretsmanager_secret_version" "devin" {
  secret_id     = aws_secretsmanager_secret.devin.id
  secret_string = var.devin_credential
}

resource "aws_secretsmanager_secret" "github" {
  count = local.has_github_token ? 1 : 0

  name                    = "${var.name}/github-token"
  recovery_window_in_days = var.secret_recovery_window_in_days
}

resource "aws_secretsmanager_secret_version" "github" {
  count = local.has_github_token ? 1 : 0

  secret_id     = aws_secretsmanager_secret.github[0].id
  secret_string = var.github_token
}

locals {
  secret_arns = concat(
    aws_secretsmanager_secret.discord[*].arn,
    aws_secretsmanager_secret.slack_bot[*].arn,
    aws_secretsmanager_secret.slack_app[*].arn,
    [aws_secretsmanager_secret.devin.arn],
    aws_secretsmanager_secret.github[*].arn,
  )

  container_secrets = concat(
    [for s in aws_secretsmanager_secret.discord : { name = "DISCORD_BOT_TOKEN", valueFrom = s.arn }],
    [for s in aws_secretsmanager_secret.slack_bot : { name = "SLACK_BOT_TOKEN", valueFrom = s.arn }],
    [for s in aws_secretsmanager_secret.slack_app : { name = "SLACK_APP_TOKEN", valueFrom = s.arn }],
    [{ name = "DEVIN_CREDENTIAL", valueFrom = aws_secretsmanager_secret.devin.arn }],
    [for s in aws_secretsmanager_secret.github : { name = "GITHUB_TOKEN", valueFrom = s.arn }],
  )
}

# ---------------------------------------------------------------- network

resource "aws_security_group" "task" {
  name        = "${var.name}-task"
  description = "Bridge task: no inbound, all outbound"
  vpc_id      = var.vpc_id

  tags = { Name = "${var.name}-task" }
}

resource "aws_vpc_security_group_egress_rule" "task_ipv4" {
  security_group_id = aws_security_group.task.id
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_security_group" "efs" {
  name        = "${var.name}-efs"
  description = "EFS: NFS from the bridge task only"
  vpc_id      = var.vpc_id

  tags = { Name = "${var.name}-efs" }
}

resource "aws_vpc_security_group_ingress_rule" "efs_from_task" {
  security_group_id            = aws_security_group.efs.id
  referenced_security_group_id = aws_security_group.task.id
  ip_protocol                  = "tcp"
  from_port                    = 2049
  to_port                      = 2049
}

# ---------------------------------------------------------------- storage

resource "aws_efs_file_system" "this" {
  encrypted = true

  tags = { Name = var.name }
}

resource "aws_efs_access_point" "this" {
  file_system_id = aws_efs_file_system.this.id

  posix_user {
    uid = 1000
    gid = 1000
  }

  root_directory {
    path = "/bridge"

    creation_info {
      owner_uid   = 1000
      owner_gid   = 1000
      permissions = "0755"
    }
  }

  tags = { Name = var.name }
}

resource "aws_efs_mount_target" "this" {
  count = length(var.private_subnet_ids)

  file_system_id  = aws_efs_file_system.this.id
  subnet_id       = var.private_subnet_ids[count.index]
  security_groups = [aws_security_group.efs.id]
}

# ---------------------------------------------------------------- IAM

data "aws_iam_policy_document" "ecs_tasks_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "execution" {
  name               = "${var.name}-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

resource "aws_iam_role_policy_attachment" "execution" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

data "aws_iam_policy_document" "execution_secrets" {
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = local.secret_arns
  }
}

resource "aws_iam_role_policy" "execution_secrets" {
  name   = "read-bot-secrets"
  role   = aws_iam_role.execution.id
  policy = data.aws_iam_policy_document.execution_secrets.json
}

# The task role is what the running container gets. It has no Secrets Manager
# access: secrets are injected by the execution role at start.
resource "aws_iam_role" "task" {
  name               = "${var.name}-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

data "aws_iam_policy_document" "task" {
  statement {
    sid = "EcsExec"
    actions = [
      "ssmmessages:CreateControlChannel",
      "ssmmessages:CreateDataChannel",
      "ssmmessages:OpenControlChannel",
      "ssmmessages:OpenDataChannel",
    ]
    resources = ["*"]
  }

  statement {
    sid = "MountEfs"
    actions = [
      "elasticfilesystem:ClientMount",
      "elasticfilesystem:ClientWrite",
    ]
    resources = [aws_efs_file_system.this.arn]

    condition {
      test     = "StringEquals"
      variable = "elasticfilesystem:AccessPointArn"
      values   = [aws_efs_access_point.this.arn]
    }
  }
}

resource "aws_iam_role_policy" "task" {
  name   = "ecs-exec-and-efs"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.task.json
}

resource "aws_iam_role_policy_attachment" "task_extra" {
  for_each   = toset(var.task_role_managed_policy_arns)
  role       = aws_iam_role.task.name
  policy_arn = each.value
}

resource "aws_iam_role_policy" "task_extra" {
  count  = var.task_role_inline_policy_json == null ? 0 : 1
  name   = "extra-inline"
  role   = aws_iam_role.task.id
  policy = var.task_role_inline_policy_json
}

# ---------------------------------------------------------------- ECS
resource "aws_cloudwatch_log_group" "this" {
  name              = "/ecs/${var.name}"
  retention_in_days = var.log_retention_days
}

resource "aws_ecs_task_definition" "this" {
  family                   = var.name
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.cpu
  memory                   = var.memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.task.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }

  volume {
    name = "data"

    efs_volume_configuration {
      file_system_id     = aws_efs_file_system.this.id
      transit_encryption = "ENABLED"

      authorization_config {
        access_point_id = aws_efs_access_point.this.id
        iam             = "ENABLED"
      }
    }
  }

  container_definitions = jsonencode([
    {
      name                   = "bridge"
      image                  = var.image
      essential              = true
      readonlyRootFilesystem = false

      environment = concat(
        [
          { name = "BRIDGE_PLATFORM", value = var.platform },
          { name = "DEVIN_MODEL", value = var.devin_model },
          { name = "REPO_URL", value = var.repo_url },
          { name = "ENABLE_SHELL_COMMAND", value = tostring(var.enable_shell_command) },
        ],
        var.platform == "discord" ? [
          { name = "DISCORD_ALLOWED_USER_IDS", value = join(",", var.allowed_user_ids) },
          { name = "DISCORD_ALLOWED_GUILD_IDS", value = join(",", var.allowed_guild_ids) },
          { name = "DISCORD_ALLOWED_CHANNEL_IDS", value = join(",", var.allowed_channel_ids) },
          ] : [
          { name = "SLACK_ALLOWED_USER_IDS", value = join(",", var.allowed_user_ids) },
          { name = "SLACK_ALLOWED_TEAM_IDS", value = join(",", var.allowed_guild_ids) },
          { name = "SLACK_ALLOWED_CHANNEL_IDS", value = join(",", var.allowed_channel_ids) },
        ],
      )

      secrets = local.container_secrets

      mountPoints = [
        { sourceVolume = "data", containerPath = "/data", readOnly = false },
      ]

      linuxParameters = { initProcessEnabled = true }

      logConfiguration = {
        logDriver = "awslogs"
        options = {
          "awslogs-group"         = aws_cloudwatch_log_group.this.name
          "awslogs-region"        = data.aws_region.current.region
          "awslogs-stream-prefix" = "bridge"
        }
      }
    },
  ])
}

resource "aws_ecs_service" "this" {
  name                   = var.name
  cluster                = var.cluster_arn
  task_definition        = aws_ecs_task_definition.this.arn
  launch_type            = "FARGATE"
  desired_count          = var.desired_count
  enable_execute_command = true

  # Stop the old task before starting the new one so two gateway connections
  # for the same bot token never overlap.
  deployment_minimum_healthy_percent = 0
  deployment_maximum_percent         = 100

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  network_configuration {
    subnets          = var.private_subnet_ids
    security_groups  = [aws_security_group.task.id]
    assign_public_ip = var.assign_public_ip
  }

  depends_on = [aws_efs_mount_target.this]
}
