resource "aws_ecs_cluster" "this" {
  name = var.name_prefix
}

resource "aws_ecr_repository" "this" {
  name = var.name_prefix

  image_scanning_configuration {
    scan_on_push = true
  }
}

# Fargate tasks only get an IPv6 address when this account setting is enabled.
# It applies to the whole account in this region.
resource "aws_ecs_account_setting_default" "dual_stack_ipv6" {
  name  = "dualStackIPv6"
  value = "enabled"
}
