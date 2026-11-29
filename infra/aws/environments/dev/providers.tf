# NO credentials, NO profiles, NO assume_role here - ever.
# `terraform validate` works offline after `terraform init -backend=false` and needs no AWS access.
provider "aws" {
  region = var.region

  # Safety rail: if this is ever run, refuse to touch any account not explicitly listed.
  allowed_account_ids = var.allowed_account_ids

  default_tags {
    tags = {
      project     = var.project
      env         = var.environment
      owner       = var.owner
      cost-center = "none-design-only"
      managed-by  = "terraform"
    }
  }
}
