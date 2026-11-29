resource "aws_ecs_cluster" "this" {
  name = var.name_prefix
}

resource "aws_ecr_repository" "this" {
  name = var.name_prefix

  image_scanning_configuration {
    scan_on_push = true
  }
}
