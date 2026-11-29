output "data_kms_key_arn" {
  value = aws_kms_key.data.arn
}

output "logs_kms_key_arn" {
  value = aws_kms_key.logs.arn
}

output "app_secret_arn" {
  value = aws_secretsmanager_secret.app.arn
}
