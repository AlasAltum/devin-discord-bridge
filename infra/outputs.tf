output "ecr_repository_url" {
  description = "ECR repository to push the bridge image to."
  value       = aws_ecr_repository.this.repository_url
}

output "cluster_name" {
  description = "ECS cluster name."
  value       = aws_ecs_cluster.this.name
}

output "service_names" {
  description = "ECS service name per bot."
  value       = { for k, m in module.bot : k => m.service_name }
}

output "log_group_names" {
  description = "CloudWatch log group per bot."
  value       = { for k, m in module.bot : k => m.log_group_name }
}

output "task_role_arns" {
  description = "ARN of the task role per bot, to attach more policies outside Terraform."
  value       = { for k, m in module.bot : k => m.task_role_arn }
}

output "private_subnet_ids" {
  description = "IDs of the subnets the tasks run in (public subnets, or private ones with enable_nat_gateway = true)."
  value       = local.task_subnet_ids
}

output "nat_public_ip" {
  description = "Public IPv4 address all bot traffic leaves from (for allow-lists). Null when there is no NAT gateway."
  value       = local.nat_public_ip
}

output "power_control_interactions_url" {
  description = "Power-control callback URL for the Discord Interactions Endpoint URL or Slack /power Request URL. Null when enable_power_control is false."
  value       = length(module.power_control) > 0 ? module.power_control[0].interactions_endpoint_url : null
}

output "power_control_log_group_name" {
  description = "Power-control Lambda log group. Null when enable_power_control is false."
  value       = length(module.power_control) > 0 ? module.power_control[0].log_group_name : null
}

output "asset_distribution_id" {
  description = "CloudFront distribution ID for private assets. Null when asset_bucket_name is null."
  value       = length(aws_cloudfront_distribution.assets) > 0 ? aws_cloudfront_distribution.assets[0].id : null
}

output "asset_distribution_domain_name" {
  description = "CloudFront domain name for private assets. Null when asset_bucket_name is null."
  value       = length(aws_cloudfront_distribution.assets) > 0 ? aws_cloudfront_distribution.assets[0].domain_name : null
}

output "asset_signing_key_pair_id" {
  description = "CloudFront public key ID used in signed asset URLs. Null when asset_bucket_name is null."
  value       = length(aws_cloudfront_public_key.assets_signing) > 0 ? aws_cloudfront_public_key.assets_signing[0].id : null
}

output "asset_signing_key_secret_arn" {
  description = "Secrets Manager ARN that must hold the PEM private key for asset URL signing. Null when asset_bucket_name is null."
  value       = length(aws_secretsmanager_secret.cloudfront_assets_signing) > 0 ? aws_secretsmanager_secret.cloudfront_assets_signing[0].arn : null
}
