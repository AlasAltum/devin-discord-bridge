locals {
  asset_distribution_enabled = var.asset_bucket_name != null
  asset_origin_id            = "assets"
}

data "aws_s3_bucket" "assets" {
  count    = local.asset_distribution_enabled ? 1 : 0
  provider = aws.asset_bucket

  bucket = var.asset_bucket_name
}

resource "aws_s3_bucket_public_access_block" "assets" {
  count    = local.asset_distribution_enabled ? 1 : 0
  provider = aws.asset_bucket

  bucket                  = data.aws_s3_bucket.assets[0].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
  skip_destroy            = true
}

data "aws_cloudfront_cache_policy" "caching_optimized" {
  count = local.asset_distribution_enabled ? 1 : 0

  name = "Managed-CachingOptimized"
}

resource "aws_cloudfront_origin_access_control" "assets" {
  count = local.asset_distribution_enabled ? 1 : 0

  name                              = "${var.name_prefix}-assets"
  description                       = "Private assets origin access"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

resource "aws_cloudfront_public_key" "assets_signing" {
  count = local.asset_distribution_enabled ? 1 : 0

  name        = "${var.name_prefix}-assets-signing"
  comment     = "Assets signed-url public key"
  encoded_key = var.cloudfront_assets_signing_public_key_pem
}

resource "aws_cloudfront_key_group" "assets_signing" {
  count = local.asset_distribution_enabled ? 1 : 0

  name    = "${var.name_prefix}-assets-signing"
  comment = "Trusted signers for private assets"
  items   = [aws_cloudfront_public_key.assets_signing[0].id]
}

resource "aws_cloudfront_distribution" "assets" {
  count = local.asset_distribution_enabled ? 1 : 0

  enabled = true
  comment = "${var.name_prefix} private assets"

  origin {
    domain_name              = data.aws_s3_bucket.assets[0].bucket_regional_domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.assets[0].id
    origin_id                = local.asset_origin_id
  }

  default_cache_behavior {
    allowed_methods        = ["GET", "HEAD"]
    cached_methods         = ["GET", "HEAD"]
    cache_policy_id        = data.aws_cloudfront_cache_policy.caching_optimized[0].id
    compress               = true
    target_origin_id       = local.asset_origin_id
    trusted_key_groups     = [aws_cloudfront_key_group.assets_signing[0].id]
    viewer_protocol_policy = "https-only"
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    cloudfront_default_certificate = true
  }
}

data "aws_iam_policy_document" "assets_cloudfront" {
  count = local.asset_distribution_enabled ? 1 : 0

  statement {
    sid       = "AllowCloudFrontRead"
    actions   = ["s3:GetObject"]
    resources = ["${data.aws_s3_bucket.assets[0].arn}/*"]

    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "AWS:SourceArn"
      values   = [aws_cloudfront_distribution.assets[0].arn]
    }
  }
}

resource "aws_s3_bucket_policy" "assets" {
  count    = local.asset_distribution_enabled ? 1 : 0
  provider = aws.asset_bucket

  bucket = data.aws_s3_bucket.assets[0].id
  policy = data.aws_iam_policy_document.assets_cloudfront[0].json
}

resource "aws_secretsmanager_secret" "cloudfront_assets_signing" {
  count = local.asset_distribution_enabled ? 1 : 0

  name                    = "${var.name_prefix}/cloudfront-assets-signing-key"
  recovery_window_in_days = var.secret_recovery_window_in_days
}

resource "aws_iam_role_policy" "cloudfront_assets_signing_read" {
  for_each = local.asset_distribution_enabled ? var.bots : {}

  name = "read-cloudfront-assets-signing-key"
  role = module.bot[each.key].task_role_name

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid      = "ReadCloudFrontAssetsSigningKey"
      Effect   = "Allow"
      Action   = "secretsmanager:GetSecretValue"
      Resource = aws_secretsmanager_secret.cloudfront_assets_signing[0].arn
    }]
  })
}
