variable "name_prefix" {
  type = string
}

variable "private_subnet_ids" {
  type = list(string)
}

variable "vpc_link_security_group_id" {
  type = string
}

variable "alb_listener_arn" {
  description = "Internal API ALB listener ARN"
  type        = string
}

variable "jwt_issuer" {
  type = string
}

variable "jwt_audiences" {
  description = "Allowed Cognito app client IDs"
  type        = list(string)
}

variable "logs_kms_key_arn" {
  type = string
}

variable "log_retention_days" {
  type    = number
  default = 30
}

variable "throttle_burst" {
  type    = number
  default = 20
}

variable "throttle_rate" {
  description = "Steady-state requests per second (also bounds usage-based cost)"
  type        = number
  default     = 10
}
