variable "name_prefix" {
  type = string
}

variable "cognito_domain_prefix" {
  description = "Globally unique Cognito hosted-UI domain prefix"
  type        = string
}

variable "ui_domain_name" {
  description = "Public DNS name of the UI (ALB), used for OAuth callback URLs"
  type        = string
}
