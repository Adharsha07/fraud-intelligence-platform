# S3 buckets: raw (raw/ + quarantine/ prefixes), policies, models, reports, audit.
# All: versioning, SSE-KMS with bucket keys, Block Public Access, BucketOwnerEnforced, TLS-only.
# The audit bucket has Object Lock; its bucket policy (TLS + CloudTrail) lives in the observability module.

data "aws_caller_identity" "current" {}

locals {
  buckets = {
    raw      = { object_lock = false }
    policies = { object_lock = false }
    models   = { object_lock = false }
    reports  = { object_lock = false }
    audit    = { object_lock = true }
  }
  # Account ID suffix keeps global bucket names unique without hard-coding anything.
  bucket_names = { for k, _ in local.buckets : k => "${var.name_prefix}-${k}-${data.aws_caller_identity.current.account_id}" }
}

resource "aws_s3_bucket" "this" {
  for_each = local.buckets

  bucket              = local.bucket_names[each.key]
  object_lock_enabled = each.value.object_lock
  force_destroy       = false
}

resource "aws_s3_bucket_ownership_controls" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "this" {
  for_each                = aws_s3_bucket.this
  bucket                  = each.value.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = var.kms_key_arn
    }
    bucket_key_enabled = true
  }
}

# Audit bucket: WORM retention for CloudTrail logs.
resource "aws_s3_bucket_object_lock_configuration" "audit" {
  bucket = aws_s3_bucket.this["audit"].id
  rule {
    default_retention {
      mode = "GOVERNANCE"
      days = var.audit_retention_days
    }
  }
  depends_on = [aws_s3_bucket_versioning.this]
}

# ---------------------------------------------------------------- lifecycle
resource "aws_s3_bucket_lifecycle_configuration" "raw" {
  bucket = aws_s3_bucket.this["raw"].id

  rule {
    id     = "raw-to-glacier"
    status = "Enabled"
    filter {
      prefix = "raw/"
    }
    transition {
      days          = 90
      storage_class = "GLACIER"
    }
    noncurrent_version_expiration {
      noncurrent_days = 30
    }
  }

  rule {
    id     = "quarantine-expire"
    status = "Enabled"
    filter {
      prefix = "quarantine/"
    }
    expiration {
      days = 180
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "reports" {
  bucket = aws_s3_bucket.this["reports"].id

  rule {
    id     = "reports-retention"
    status = "Enabled"
    filter {}
    transition {
      days          = 90
      storage_class = "STANDARD_IA"
    }
    expiration {
      days = var.report_retention_days
    }
  }
}

# ---------------------------------------------------------------- TLS-only bucket policies (non-audit)
data "aws_iam_policy_document" "tls_only" {
  for_each = { for k, v in aws_s3_bucket.this : k => v if k != "audit" }

  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      each.value.arn,
      "${each.value.arn}/*",
    ]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "tls_only" {
  for_each   = data.aws_iam_policy_document.tls_only
  bucket     = aws_s3_bucket.this[each.key].id
  policy     = each.value.json
  depends_on = [aws_s3_bucket_public_access_block.this]
}

# ---------------------------------------------------------------- EventBridge notifications
# raw/ uploads start the ingest state machine; policies uploads trigger re-indexing.
resource "aws_s3_bucket_notification" "eventbridge" {
  for_each    = toset(["raw", "policies"])
  bucket      = aws_s3_bucket.this[each.key].id
  eventbridge = true
}
