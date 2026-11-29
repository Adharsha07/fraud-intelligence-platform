# Local state only. A remote S3 backend would itself be a billable AWS resource and is NOT configured.
# State files (*.tfstate) are git-ignored. Never use HCP Terraform / Terraform Cloud (account + paid tiers).
terraform {
  backend "local" {
    path = "terraform.tfstate"
  }
}

# Example only (requires an existing, separately approved state bucket - DO NOT ENABLE without approval):
# terraform {
#   backend "s3" {
#     bucket       = "<state-bucket-name>"
#     key          = "fraudintel/dev/terraform.tfstate"
#     region       = "<region>"
#     encrypt      = true
#     use_lockfile = true
#   }
# }
