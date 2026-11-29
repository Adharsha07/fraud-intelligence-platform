variable "name_prefix" {
  type = string
}

variable "logs_kms_key_arn" {
  type = string
}

variable "alarm_emails" {
  description = "Alarm/budget recipients (placeholder in tfvars.example; never commit real addresses)"
  type        = list(string)
  default     = []
}

variable "api_gateway_id" {
  type = string
}

variable "api_alb_arn_suffix" {
  type = string
}

variable "state_machine_arns" {
  description = "Map name => state machine ARN"
  type        = map(string)
}

variable "lambda_function_names" {
  description = "Map key => Lambda function name"
  type        = map(string)
}

variable "audit_bucket_id" {
  type = string
}

variable "audit_bucket_arn" {
  type = string
}

variable "monthly_budget_usd" {
  description = "Monthly budget used for alerting (alerts only; does not cap spend)"
  type        = number
  default     = 10
}

variable "budget_alert_thresholds_pct" {
  description = "Percent-of-budget thresholds; with 10 USD these are 1/5/10 USD (COST_REPORT section 7)"
  type        = list(number)
  default     = [10, 50, 100]
}
