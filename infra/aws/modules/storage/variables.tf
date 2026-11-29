variable "name_prefix" {
  description = "Prefix for bucket names"
  type        = string
}

variable "kms_key_arn" {
  description = "KMS key for SSE-KMS"
  type        = string
}

variable "audit_retention_days" {
  description = "Object Lock (GOVERNANCE) default retention for the audit bucket"
  type        = number
  default     = 365
}

variable "report_retention_days" {
  description = "Investigation report retention (e.g. 7 years for fraud case files)"
  type        = number
  default     = 2555
}
