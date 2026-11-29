# Batch pipelines:
#   - Lambda functions (one container image, one handler per function) for ingest, scoring, indexing,
#     training-data export, model evaluation/registration, approval requests and promotion.
#   - Step Functions: "ingest" (S3 raw/ upload) and "retrain" (weekly schedule or manual) with a
#     HUMAN APPROVAL step implemented as lambda:invoke.waitForTaskToken. The task token is stored by the
#     request_approval Lambda; an admin approves/rejects via the API, which calls SendTaskSuccess/Failure.
#   - EventBridge rules: S3 raw/ -> ingest SFN, S3 policies -> index Lambda, schedule -> retrain SFN.
#
# COST NOTE: Lambda/SFN/EventBridge are usage-based (free allowances exist, then per request/transition);
# the retrain SFN starts a SageMaker training job (per instance-second).

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.name

  # handler = container CMD override (module.function); all functions share var.pipeline_image_uri.
  functions = {
    ingest                = { handler = "fraudintel.aws.handlers.ingest", memory = 1024, timeout = 900 }
    score_new             = { handler = "fraudintel.aws.handlers.score_new", memory = 1024, timeout = 900 }
    index_policies        = { handler = "fraudintel.aws.handlers.index_policies", memory = 512, timeout = 300 }
    export_training_data  = { handler = "fraudintel.aws.handlers.export_training_data", memory = 1024, timeout = 600 }
    evaluate_and_register = { handler = "fraudintel.aws.handlers.evaluate_and_register", memory = 512, timeout = 120 }
    request_approval      = { handler = "fraudintel.aws.handlers.request_approval", memory = 256, timeout = 30 }
    promote_model         = { handler = "fraudintel.aws.handlers.promote_model", memory = 256, timeout = 60 }
  }

  fn_names = { for k, _ in local.functions : k => "${var.name_prefix}-${replace(k, "_", "-")}" }
}

# ---------------------------------------------------------------- Lambda role (shared; scoped to prefixes)
data "aws_iam_policy_document" "lambda_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda" {
  name               = "${var.name_prefix}-pipelines-lambda"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

resource "aws_iam_role_policy_attachment" "lambda_vpc" {
  role       = aws_iam_role.lambda.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
}

resource "aws_iam_role_policy_attachment" "lambda_xray" {
  role       = aws_iam_role.lambda.name
  policy_arn = "arn:aws:iam::aws:policy/AWSXRayDaemonWriteAccess"
}

data "aws_iam_policy_document" "lambda" {
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = [for lg in aws_cloudwatch_log_group.lambda : "${lg.arn}:*"]
  }
  statement {
    sid       = "RawRead"
    actions   = ["s3:GetObject"]
    resources = ["${var.bucket_arns["raw"]}/raw/*"]
  }
  statement {
    sid       = "RawWriteQuarantineAndTraining"
    actions   = ["s3:PutObject"]
    resources = ["${var.bucket_arns["raw"]}/quarantine/*", "${var.bucket_arns["raw"]}/training/*"]
  }
  statement {
    sid       = "PoliciesRead"
    actions   = ["s3:GetObject"]
    resources = ["${var.bucket_arns["policies"]}/*"]
  }
  statement {
    sid       = "PoliciesList"
    actions   = ["s3:ListBucket"]
    resources = [var.bucket_arns["policies"]]
  }
  statement {
    sid       = "ModelsReadWrite"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${var.bucket_arns["models"]}/models/*"]
  }
  statement {
    sid       = "Kms"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [var.data_kms_key_arn]
  }
  statement {
    sid       = "DbSecret"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [var.db_secret_arn]
  }
  statement {
    sid = "ModelRegistry"
    actions = [
      "sagemaker:CreateModelPackage", "sagemaker:UpdateModelPackage",
      "sagemaker:DescribeModelPackage", "sagemaker:ListModelPackages",
    ]
    resources = [
      var.model_package_group_arn,
      "arn:aws:sagemaker:${local.region}:${local.account_id}:model-package/${var.model_package_group_name}/*",
    ]
  }
  statement {
    sid       = "EmbedPolicies"
    actions   = ["bedrock:InvokeModel"]
    resources = [var.bedrock_embed_model_arn]
  }
}

resource "aws_iam_role_policy" "lambda" {
  name   = "pipelines"
  role   = aws_iam_role.lambda.id
  policy = data.aws_iam_policy_document.lambda.json
}

# ---------------------------------------------------------------- Lambda functions
resource "aws_cloudwatch_log_group" "lambda" {
  for_each          = local.fn_names
  name              = "/aws/lambda/${each.value}"
  retention_in_days = var.log_retention_days
  kms_key_id        = var.logs_kms_key_arn
}

resource "aws_lambda_function" "this" {
  for_each = local.functions

  function_name                  = local.fn_names[each.key]
  role                           = aws_iam_role.lambda.arn
  package_type                   = "Image"
  image_uri                      = var.pipeline_image_uri
  architectures                  = ["arm64"]
  memory_size                    = each.value.memory
  timeout                        = each.value.timeout
  reserved_concurrent_executions = var.lambda_reserved_concurrency
  kms_key_arn                    = var.data_kms_key_arn

  image_config {
    command = [each.value.handler]
  }

  vpc_config {
    subnet_ids         = var.private_subnet_ids
    security_group_ids = [var.lambda_security_group_id]
  }

  environment {
    variables = {
      FRAUDINTEL_ENV                 = var.environment
      FRAUDINTEL_LOG_FORMAT          = "json"
      FRAUDINTEL_DB_HOST             = var.db_endpoint
      FRAUDINTEL_DB_NAME             = var.db_name
      FRAUDINTEL_DB_SECRET_ARN       = var.db_secret_arn
      FRAUDINTEL_RAW_BUCKET          = var.bucket_ids["raw"]
      FRAUDINTEL_POLICIES_BUCKET     = var.bucket_ids["policies"]
      FRAUDINTEL_MODELS_BUCKET       = var.bucket_ids["models"]
      FRAUDINTEL_MODEL_PACKAGE_GROUP = var.model_package_group_name
      FRAUDINTEL_PROMOTE_TOLERANCE   = "0.01"
      FRAUDINTEL_EMBEDDING_PROVIDER  = "bedrock"
      FRAUDINTEL_BEDROCK_EMBED_MODEL = var.bedrock_embed_model_id
    }
  }

  tracing_config {
    mode = "Active"
  }

  logging_config {
    log_format = "JSON"
    log_group  = aws_cloudwatch_log_group.lambda[each.key].name
  }
}

# ---------------------------------------------------------------- Step Functions
resource "aws_cloudwatch_log_group" "sfn" {
  name              = "/aws/vendedlogs/states/${var.name_prefix}"
  retention_in_days = var.log_retention_days
  kms_key_id        = var.logs_kms_key_arn
}

data "aws_iam_policy_document" "sfn_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["states.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "sfn" {
  name               = "${var.name_prefix}-sfn"
  assume_role_policy = data.aws_iam_policy_document.sfn_trust.json
}

data "aws_iam_policy_document" "sfn" {
  statement {
    sid       = "InvokePipelineLambdas"
    actions   = ["lambda:InvokeFunction"]
    resources = [for f in aws_lambda_function.this : f.arn]
  }
  statement {
    sid       = "TrainingJobs"
    actions   = ["sagemaker:CreateTrainingJob", "sagemaker:DescribeTrainingJob", "sagemaker:StopTrainingJob", "sagemaker:AddTags"]
    resources = ["arn:aws:sagemaker:${local.region}:${local.account_id}:training-job/${var.training_job_prefix}-*"]
  }
  statement {
    sid       = "PassTrainingRole"
    actions   = ["iam:PassRole"]
    resources = [var.training_role_arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["sagemaker.amazonaws.com"]
    }
  }
  statement {
    sid       = "SyncTrainingJobEvents" # required by the .sync integration
    actions   = ["events:PutTargets", "events:PutRule", "events:DescribeRule"]
    resources = ["arn:aws:events:${local.region}:${local.account_id}:rule/StepFunctionsGetEventsForSageMakerTrainingJobsRule"]
  }
  statement {
    sid = "LogDelivery" # these CloudWatch Logs delivery APIs do not support resource-level permissions
    actions = [
      "logs:CreateLogDelivery", "logs:GetLogDelivery", "logs:UpdateLogDelivery", "logs:DeleteLogDelivery",
      "logs:ListLogDeliveries", "logs:PutResourcePolicy", "logs:DescribeResourcePolicies", "logs:DescribeLogGroups",
    ]
    resources = ["*"]
  }
  statement {
    sid       = "XRay"
    actions   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords", "xray:GetSamplingRules", "xray:GetSamplingTargets"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "sfn" {
  name   = "sfn"
  role   = aws_iam_role.sfn.id
  policy = data.aws_iam_policy_document.sfn.json
}

resource "aws_sfn_state_machine" "ingest" {
  name     = "${var.name_prefix}-ingest"
  role_arn = aws_iam_role.sfn.arn
  type     = "STANDARD"

  definition = templatefile("${path.module}/sfn/ingest.asl.json", {
    ingest_fn    = aws_lambda_function.this["ingest"].arn
    score_new_fn = aws_lambda_function.this["score_new"].arn
  })

  logging_configuration {
    log_destination        = "${aws_cloudwatch_log_group.sfn.arn}:*"
    include_execution_data = false # never log transaction payloads
    level                  = "ERROR"
  }

  tracing_configuration {
    enabled = true
  }
}

resource "aws_sfn_state_machine" "retrain" {
  name     = "${var.name_prefix}-retrain"
  role_arn = aws_iam_role.sfn.arn
  type     = "STANDARD"

  definition = templatefile("${path.module}/sfn/retrain.asl.json", {
    export_fn              = aws_lambda_function.this["export_training_data"].arn
    evaluate_fn            = aws_lambda_function.this["evaluate_and_register"].arn
    request_approval_fn    = aws_lambda_function.this["request_approval"].arn
    promote_fn             = aws_lambda_function.this["promote_model"].arn
    training_job_prefix    = var.training_job_prefix
    training_image_uri     = var.training_image_uri
    training_role_arn      = var.training_role_arn
    training_instance_type = var.training_instance_type
    models_bucket          = var.bucket_ids["models"]
    kms_key_arn            = var.data_kms_key_arn
    approval_timeout_s     = var.approval_timeout_seconds
  })

  logging_configuration {
    log_destination        = "${aws_cloudwatch_log_group.sfn.arn}:*"
    include_execution_data = false
    level                  = "ERROR"
  }

  tracing_configuration {
    enabled = true
  }
}

# ---------------------------------------------------------------- EventBridge
data "aws_iam_policy_document" "events_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "events" {
  name               = "${var.name_prefix}-events"
  assume_role_policy = data.aws_iam_policy_document.events_trust.json
}

data "aws_iam_policy_document" "events" {
  statement {
    actions   = ["states:StartExecution"]
    resources = [aws_sfn_state_machine.ingest.arn, aws_sfn_state_machine.retrain.arn]
  }
}

resource "aws_iam_role_policy" "events" {
  name   = "start-sfn"
  role   = aws_iam_role.events.id
  policy = data.aws_iam_policy_document.events.json
}

resource "aws_cloudwatch_event_rule" "raw_uploaded" {
  name        = "${var.name_prefix}-raw-uploaded"
  description = "New file under raw/ starts the ingest pipeline"
  event_pattern = jsonencode({
    source        = ["aws.s3"]
    "detail-type" = ["Object Created"]
    detail = {
      bucket = { name = [var.bucket_ids["raw"]] }
      object = { key = [{ prefix = "raw/" }] }
    }
  })
}

resource "aws_cloudwatch_event_target" "raw_uploaded" {
  rule     = aws_cloudwatch_event_rule.raw_uploaded.name
  arn      = aws_sfn_state_machine.ingest.arn
  role_arn = aws_iam_role.events.arn
}

resource "aws_cloudwatch_event_rule" "policies_uploaded" {
  name        = "${var.name_prefix}-policies-uploaded"
  description = "Policy document upload triggers re-indexing (Titan embeddings -> pgvector)"
  event_pattern = jsonencode({
    source        = ["aws.s3"]
    "detail-type" = ["Object Created", "Object Deleted"]
    detail = {
      bucket = { name = [var.bucket_ids["policies"]] }
    }
  })
}

resource "aws_cloudwatch_event_target" "policies_uploaded" {
  rule = aws_cloudwatch_event_rule.policies_uploaded.name
  arn  = aws_lambda_function.this["index_policies"].arn
}

resource "aws_lambda_permission" "policies_uploaded" {
  statement_id  = "AllowEventBridgeIndexPolicies"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.this["index_policies"].function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.policies_uploaded.arn
}

resource "aws_cloudwatch_event_rule" "retrain_schedule" {
  name                = "${var.name_prefix}-retrain-weekly"
  description         = "Weekly retrain (disabled by default)"
  schedule_expression = var.retrain_schedule
  state               = var.enable_retrain_schedule ? "ENABLED" : "DISABLED"
}

resource "aws_cloudwatch_event_target" "retrain_schedule" {
  rule     = aws_cloudwatch_event_rule.retrain_schedule.name
  arn      = aws_sfn_state_machine.retrain.arn
  role_arn = aws_iam_role.events.arn
  input    = jsonencode({ trigger = "schedule" })
}
