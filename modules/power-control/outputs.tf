output "interactions_endpoint_url" {
  description = "URL to paste into the Discord control application's Interactions Endpoint URL or the Slack /power command Request URL."
  value       = "${trimsuffix(aws_apigatewayv2_stage.this.invoke_url, "/")}/interactions"
}

output "lambda_function_name" {
  description = "Power-control Lambda function name."
  value       = aws_lambda_function.this.function_name
}

output "log_group_name" {
  description = "Power-control Lambda CloudWatch log group."
  value       = aws_cloudwatch_log_group.lambda.name
}
