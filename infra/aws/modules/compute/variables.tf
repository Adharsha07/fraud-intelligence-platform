variable "name_prefix" {
  type = string
}

variable "environment" {
  type = string
}

variable "vpc_id" {
  type = string
}

variable "public_subnet_ids" {
  type = list(string)
}

variable "private_subnet_ids" {
  type = list(string)
}

variable "security_group_ids" {
  description = "Map from the network module (ui_alb, api_alb, ecs_ui, ecs_api, ...)"
  type        = map(string)
}

variable "data_kms_key_arn" {
  type = string
}

variable "logs_kms_key_arn" {
  type = string
}

variable "log_retention_days" {
  type    = number
  default = 30
}

variable "api_image" {
  description = "API image URI, pinned by digest (ECR)"
  type        = string
}

variable "ui_image" {
  description = "UI image URI, pinned by digest (ECR)"
  type        = string
}

variable "api_cpu" {
  type    = number
  default = 512
}

variable "api_memory" {
  type    = number
  default = 1024
}

variable "ui_cpu" {
  type    = number
  default = 256
}

variable "ui_memory" {
  type    = number
  default = 512
}

variable "api_desired_count" {
  type    = number
  default = 1
}

variable "api_max_count" {
  type    = number
  default = 3
}

variable "ui_desired_count" {
  type    = number
  default = 1
}

variable "container_insights" {
  description = "ECS Container Insights (extra CloudWatch cost)"
  type        = bool
  default     = false
}

variable "enable_waf" {
  description = "Attach a WAF web ACL to the public UI ALB (monthly fee per ACL + rule)"
  type        = bool
  default     = true
}

variable "deletion_protection" {
  type    = bool
  default = true
}

variable "ui_certificate_arn" {
  description = "ACM certificate ARN for the UI HTTPS listener"
  type        = string
}

variable "cognito_user_pool_arn" {
  type = string
}

variable "cognito_ui_client_id" {
  type = string
}

variable "cognito_user_pool_domain" {
  type = string
}

variable "jwt_issuer" {
  type = string
}

variable "jwt_audience" {
  type = string
}

variable "db_endpoint" {
  type = string
}

variable "db_name" {
  type = string
}

variable "db_secret_arn" {
  type = string
}

variable "reports_bucket_arn" {
  type = string
}

variable "reports_bucket_name" {
  type = string
}

variable "models_bucket_arn" {
  type = string
}

variable "models_bucket_name" {
  type = string
}

variable "bedrock_model_arns" {
  description = "Exact Bedrock model (or inference profile) ARNs the API may invoke"
  type        = list(string)
}

variable "bedrock_chat_model_id" {
  type = string
}

variable "bedrock_embed_model_id" {
  type = string
}

variable "retrain_state_machine_arn" {
  description = "Retrain state machine; the API sends the model-promotion approval task token result"
  type        = string
}
