output "model_package_group_name" {
  value = aws_sagemaker_model_package_group.fraud.model_package_group_name
}

output "model_package_group_arn" {
  value = aws_sagemaker_model_package_group.fraud.arn
}

output "training_role_arn" {
  value = aws_iam_role.training.arn
}

output "endpoint_name" {
  value = var.enable_serverless_endpoint ? aws_sagemaker_endpoint.fraud[0].name : null
}
