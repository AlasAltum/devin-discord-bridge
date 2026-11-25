provider "aws" {
  region  = var.aws_region
  profile = var.aws_profile # null: standard credential chain
}
