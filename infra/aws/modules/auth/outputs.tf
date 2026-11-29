output "user_pool_id" {
  value = aws_cognito_user_pool.this.id
}

output "user_pool_arn" {
  value = aws_cognito_user_pool.this.arn
}

output "user_pool_domain" {
  value = aws_cognito_user_pool_domain.this.domain
}

output "ui_client_id" {
  value = aws_cognito_user_pool_client.ui.id
}

output "issuer_url" {
  description = "JWT issuer for the API Gateway authorizer and in-app validation"
  value       = "https://cognito-idp.${data.aws_region.current.name}.amazonaws.com/${aws_cognito_user_pool.this.id}"
}
