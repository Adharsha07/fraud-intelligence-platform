variable "name_prefix" {
  type = string
}

variable "private_subnet_ids" {
  type = list(string)
}

variable "db_security_group_id" {
  type = string
}

variable "kms_key_arn" {
  type = string
}

variable "engine_major_version" {
  description = "Aurora PostgreSQL major version (parameter group family suffix)"
  type        = string
  default     = "16"
}

variable "engine_version" {
  description = "Aurora PostgreSQL engine version (must support pgvector and, for min_acu = 0, auto-pause). Verify at deploy time."
  type        = string
  default     = "16.6"
}

variable "database_name" {
  type    = string
  default = "fraudintel"
}

variable "min_acu" {
  description = "Serverless v2 minimum ACUs (0 = auto-pause when idle, if supported)"
  type        = number
  default     = 0
}

variable "max_acu" {
  description = "Serverless v2 maximum ACUs (caps cost exposure)"
  type        = number
  default     = 2
}

variable "seconds_until_auto_pause" {
  type    = number
  default = 600
}

variable "deletion_protection" {
  type    = bool
  default = true
}
