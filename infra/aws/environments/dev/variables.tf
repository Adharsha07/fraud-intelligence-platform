variable "project" {
  type    = string
  default = "fraudintel"
}

variable "environment" {
  type    = string
  default = "dev"
}

variable "owner" {
  description = "Tag value for resource ownership (team or role, not a personal name)"
  type        = string
  default     = "platform-team"
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "allowed_account_ids" {
  description = "Provider guard: the only AWS account IDs this config may touch. Placeholder only; set at approval time."
  type        = list(string)
  default     = null
}

# ---------------------------------------------------------------- network
variable "vpc_cidr" {
  type    = string
  default = "10.40.0.0/16"
}

variable "interface_endpoints" {
  description = "Interface VPC endpoints (each bills hourly per AZ). Trim if a dependency is not used."
  type        = list(string)
  default = [
    "ecr.api",
    "ecr.dkr",
    "logs",
    "secretsmanager",
    "bedrock-runtime",
    "sagemaker.api",
    "states",
    "monitoring",
  ]
}

variable "ui_allowed_cidrs" {
  description = "CIDRs allowed to reach the UI ALB. Restrict to known office/VPN ranges for a demo."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

# ---------------------------------------------------------------- DNS / TLS / auth
variable "ui_domain_name" {
  description = "Public DNS name for the UI, e.g. fraud-ui.example.com (placeholder)"
  type        = string
}

variable "ui_certificate_arn" {
  description = "ACM certificate ARN covering ui_domain_name (placeholder; created/validated out-of-band)"
  type        = string
}

variable "cognito_domain_prefix" {
  description = "Globally unique Cognito hosted-UI prefix"
  type        = string
}

# ---------------------------------------------------------------- images (pin by digest)
variable "api_image" {
  type = string
}

variable "ui_image" {
  type = string
}

variable "pipeline_image_uri" {
  type = string
}

variable "training_image_uri" {
  type = string
}

# ---------------------------------------------------------------- Bedrock
variable "bedrock_chat_model_id" {
  description = "Small Bedrock chat model chosen at deploy time (verify regional availability / inference profile)"
  type        = string
  default     = "amazon.nova-micro-v1:0"
}

variable "bedrock_embed_model_id" {
  type    = string
  default = "amazon.titan-embed-text-v2:0"
}

# ---------------------------------------------------------------- sizing / cost guards
variable "db_min_acu" {
  type    = number
  default = 0
}

variable "db_max_acu" {
  type    = number
  default = 2
}

variable "api_desired_count" {
  type    = number
  default = 1
}

variable "api_max_count" {
  type    = number
  default = 3
}

variable "enable_waf" {
  type    = bool
  default = true
}

variable "enable_sagemaker_endpoint" {
  type    = bool
  default = false
}

variable "enable_retrain_schedule" {
  type    = bool
  default = false
}

variable "log_retention_days" {
  type    = number
  default = 30
}

variable "deletion_protection" {
  type    = bool
  default = true
}

variable "alarm_emails" {
  type    = list(string)
  default = []
}

variable "monthly_budget_usd" {
  type    = number
  default = 10
}
