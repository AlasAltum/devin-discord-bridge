locals {
  service_arns             = [for service in values(var.services) : service.arn]
  service_env              = { for key, service in var.services : key => { name = service.name } }
  has_slack_signing_secret = nonsensitive(var.slack_signing_secret != null)
}

resource "aws_secretsmanager_secret" "slack_signing" {
  count = local.has_slack_signing_secret ? 1 : 0

  name                    = "${var.name}-slack-signing"
  recovery_window_in_days = var.secret_recovery_window_in_days
}

resource "aws_secretsmanager_secret_version" "slack_signing" {
  count = local.has_slack_signing_secret ? 1 : 0

  secret_id     = aws_secretsmanager_secret.slack_signing[0].id
  secret_string = var.slack_signing_secret
}

data "archive_file" "lambda" {
  type        = "zip"
  source_dir  = "${path.module}/src"
  output_path = "${path.root}/.terraform/${var.name}-lambda.zip"
}

resource "aws_cloudwatch_log_group" "lambda" {
  name              = "/aws/lambda/${var.name}"
  retention_in_days = var.log_retention_days
}

data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda" {
  name               = var.name
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

data "aws_iam_policy_document" "lambda" {
  statement {
    sid       = "ControlEcsServices"
    actions   = ["ecs:DescribeServices", "ecs:UpdateService"]
    resources = local.service_arns
  }

  statement {
    sid       = "WriteLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.lambda.arn}:*"]
  }

  statement {
    sid       = "InvokePowerTask"
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.this.arn]
  }

  dynamic "statement" {
    for_each = local.has_slack_signing_secret ? [1] : []

    content {
      sid       = "ReadSlackSigningSecret"
      actions   = ["secretsmanager:GetSecretValue"]
      resources = [aws_secretsmanager_secret.slack_signing[0].arn]
    }
  }
}

resource "aws_iam_role_policy" "lambda" {
  name   = "power-control"
  role   = aws_iam_role.lambda.id
  policy = data.aws_iam_policy_document.lambda.json
}

resource "aws_lambda_function" "this" {
  function_name    = var.name
  role             = aws_iam_role.lambda.arn
  runtime          = "nodejs26.x"
  handler          = "index.handler"
  architectures    = ["arm64"]
  filename         = data.archive_file.lambda.output_path
  source_code_hash = data.archive_file.lambda.output_base64sha256
  timeout          = 15
  memory_size      = 128

  environment {
    variables = {
      DISCORD_PUBLIC_KEY       = var.discord_public_key != null ? var.discord_public_key : ""
      ALLOWED_USER_IDS         = join(",", var.allowed_user_ids)
      ALLOWED_GUILD_IDS        = join(",", var.allowed_guild_ids)
      SLACK_SIGNING_SECRET_ARN = local.has_slack_signing_secret ? aws_secretsmanager_secret.slack_signing[0].arn : ""
      SLACK_ALLOWED_USER_IDS   = join(",", var.slack_allowed_user_ids)
      SLACK_ALLOWED_TEAM_IDS   = join(",", var.slack_allowed_team_ids)
      ECS_CLUSTER              = var.cluster_arn
      SERVICES_JSON            = jsonencode(local.service_env)
    }
  }
}

resource "aws_apigatewayv2_api" "this" {
  name          = var.name
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_integration" "lambda" {
  api_id                 = aws_apigatewayv2_api.this.id
  integration_type       = "AWS_PROXY"
  integration_method     = "POST"
  integration_uri        = aws_lambda_function.this.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "interactions" {
  api_id    = aws_apigatewayv2_api.this.id
  route_key = "POST /interactions"
  target    = "integrations/${aws_apigatewayv2_integration.lambda.id}"
}

resource "aws_apigatewayv2_stage" "this" {
  api_id      = aws_apigatewayv2_api.this.id
  name        = "$default"
  auto_deploy = true

  default_route_settings {
    throttling_burst_limit = 10
    throttling_rate_limit  = 5
  }
}

resource "aws_lambda_permission" "api_gateway" {
  statement_id  = "AllowApiGatewayInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.this.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.this.execution_arn}/*/*"
}
