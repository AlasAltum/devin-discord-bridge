provider "aws" {
  region  = var.aws_region
  profile = var.aws_profile # null: standard credential chain
}

provider "aws" {
  alias   = "asset_bucket"
  region  = var.asset_bucket_region
  profile = var.aws_profile
}
