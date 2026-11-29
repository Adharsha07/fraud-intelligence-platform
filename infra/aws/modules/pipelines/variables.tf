variable "name_prefix" {
  type = string
}

variable "environment" {
  type = string
}

variable "private_subnet_ids" {
  type = list(string)
}

variable "lambda_security_group_id" {
  type = string
}

variable "pipeline_image_uri" {
  description = "Lambda container image (same fraudintel package), pinned by digest"
  type        = string
}

variable "lambda_reserved_concurrency" {
  description = "Per-function reserved concurrency (-1 = unreserved). Set a small cap (e.g. 2) to bound runaway cost if the account limit allows."
  type        = number
  default     = -1
}

variable "bucket_ids" {
  type = map(string)
}

variable "bucket_arns" {
  type = map(string)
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

variable "db_endpoint" {
  type = string
}

variable "db_name" {
  type = string
}

variable "db_secret_arn" {
  type = string
}

variable "model_package_group_name" {
  type = string
}

variable "model_package_group_arn" {
  type = string
}

variable "training_role_arn" {
  type = string
}

variable "training_image_uri" {
  description = "Training container (fraudintel train entrypoint, SageMaker-compatible), pinned by digest"
  type        = string
}

variable "training_instance_type" {
  type    = string
  default = "ml.m5.large"
}

variable "training_job_prefix" {
  description = "Training job name prefix (job name = prefix-<execution name>, max 63 chars)"
  type        = string
  default     = "fi-train"
}

variable "approval_timeout_seconds" {
  description = "How long the retrain workflow waits for a human promotion decision"
  type        = number
  default     = 604800 # 7 days
}

variable "bedrock_embed_model_id" {
  type = string
}

variable "bedrock_embed_model_arn" {
  type = string
}

variable "retrain_schedule" {
  type    = string
  default = "cron(0 3 ? * SUN *)"
}

variable "enable_retrain_schedule" {
  description = "Scheduled retraining starts billable SageMaker jobs; disabled by default"
  type        = bool
  default     = false
}
