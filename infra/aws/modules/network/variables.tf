variable "name_prefix" {
  description = "Prefix for resource names, e.g. fraudintel-dev"
  type        = string
}

variable "vpc_cidr" {
  description = "VPC CIDR block (/16 recommended; subnets are /20)"
  type        = string
}

variable "interface_endpoints" {
  description = "Interface VPC endpoint service suffixes (each bills hourly per AZ)"
  type        = list(string)
}

variable "ui_allowed_cidrs" {
  description = "CIDRs allowed to reach the public UI ALB"
  type        = list(string)
}
