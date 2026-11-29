# SageMaker: model package group (registry), training-job execution role, and an OPTIONAL
# serverless inference endpoint (disabled by default - scoring runs in-process in the API, "Option A").
#
# COST NOTE: training jobs bill per instance-second while running; the serverless endpoint
# (if enabled) bills per request duration. No always-on real-time endpoint is defined.

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.name
}

resource "aws_sagemaker_model_package_group" "fraud" {
  model_package_group_name        = "${var.name_prefix}-fraud-model"
  model_package_group_description = "Fraud scoring models (sklearn GBC / XGBoost). Promotion requires manual approval."
}

# ---------------------------------------------------------------- training role
data "aws_iam_policy_document" "sagemaker_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["sagemaker.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "training" {
  name               = "${var.name_prefix}-sm-training"
  assume_role_policy = data.aws_iam_policy_document.sagemaker_trust.json
}

data "aws_iam_policy_document" "training" {
  statement {
    sid       = "ReadTrainingData"
    actions   = ["s3:GetObject"]
    resources = ["${var.raw_bucket_arn}/training/*"]
  }
  statement {
    sid       = "ListTrainingData"
    actions   = ["s3:ListBucket"]
    resources = [var.raw_bucket_arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["training/*"]
    }
  }
  statement {
    sid       = "WriteModelArtifacts"
    actions   = ["s3:PutObject", "s3:GetObject"]
    resources = ["${var.models_bucket_arn}/models/*"]
  }
  statement {
    sid       = "Kms"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [var.data_kms_key_arn]
  }
  statement {
    sid       = "TrainingLogs"
    actions   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["arn:aws:logs:${local.region}:${local.account_id}:log-group:/aws/sagemaker/TrainingJobs*"]
  }
  statement {
    sid       = "TrainingMetrics"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"] # no resource-level permissions for PutMetricData; scoped by namespace
    condition {
      test     = "StringLike"
      variable = "cloudwatch:namespace"
      values   = ["/aws/sagemaker/*"]
    }
  }
}

resource "aws_iam_role_policy" "training" {
  name   = "training"
  role   = aws_iam_role.training.id
  policy = data.aws_iam_policy_document.training.json
}

# ---------------------------------------------------------------- optional serverless endpoint (Option B)
resource "aws_sagemaker_model" "fraud" {
  count              = var.enable_serverless_endpoint ? 1 : 0
  name               = "${var.name_prefix}-fraud"
  execution_role_arn = aws_iam_role.training.arn

  primary_container {
    image          = var.inference_image_uri
    model_data_url = var.model_data_url
  }
}

resource "aws_sagemaker_endpoint_configuration" "fraud" {
  count       = var.enable_serverless_endpoint ? 1 : 0
  name_prefix = "${var.name_prefix}-fraud-"

  production_variants {
    variant_name = "primary"
    model_name   = aws_sagemaker_model.fraud[0].name

    serverless_config {
      memory_size_in_mb = 2048
      max_concurrency   = 2 # caps concurrent (billable) invocations
    }
  }

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_sagemaker_endpoint" "fraud" {
  count                = var.enable_serverless_endpoint ? 1 : 0
  name                 = "${var.name_prefix}-fraud"
  endpoint_config_name = aws_sagemaker_endpoint_configuration.fraud[0].name
}
