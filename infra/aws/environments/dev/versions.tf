terraform {
  required_version = ">= 1.6.0, < 2.0.0"

  required_providers {
    aws = {
      source = "hashicorp/aws"
      # 5.x line per docs/AWS_DESIGN.md. >= 5.80 for Aurora seconds_until_auto_pause / Lambda logging_config.
      version = ">= 5.80.0, < 6.0.0"
    }
  }
}
