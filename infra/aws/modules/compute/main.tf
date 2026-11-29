# ECR repositories, ECS Fargate cluster, API (FastAPI + LangGraph) and UI (Streamlit) services,
# a public UI ALB with Cognito authentication + WAF, and an internal API ALB (target of the API Gateway VPC link).
#
# COST NOTE: two ALBs (hourly + LCU), Fargate tasks 24x7, WAF web ACL + rules, ECR storage.
# Graviton (ARM64) tasks are used: cheaper per vCPU-hour and images build natively on Apple Silicon.

data "aws_region" "current" {}

locals {
  region         = data.aws_region.current.name
  api_log_group  = "/ecs/${var.name_prefix}-api"
  ui_log_group   = "/ecs/${var.name_prefix}-ui"
  container_user = "10001:10001"
}

# ---------------------------------------------------------------- ECR
resource "aws_ecr_repository" "this" {
  for_each             = toset(["api", "ui", "pipelines"])
  name                 = "${var.name_prefix}/${each.key}"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "KMS"
    kms_key         = var.data_kms_key_arn
  }
}

resource "aws_ecr_lifecycle_policy" "this" {
  for_each   = aws_ecr_repository.this
  repository = each.value.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep the last 10 images"
      selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 10 }
      action       = { type = "expire" }
    }]
  })
}

# ---------------------------------------------------------------- Cluster + logs
resource "aws_ecs_cluster" "this" {
  name = "${var.name_prefix}-cluster"

  setting {
    name  = "containerInsights"
    value = var.container_insights ? "enabled" : "disabled"
  }
}

resource "aws_cloudwatch_log_group" "ecs" {
  for_each          = { api = local.api_log_group, ui = local.ui_log_group }
  name              = each.value
  retention_in_days = var.log_retention_days
  kms_key_id        = var.logs_kms_key_arn
}

# ---------------------------------------------------------------- IAM
data "aws_iam_policy_document" "ecs_tasks_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "execution" {
  name               = "${var.name_prefix}-ecs-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_trust.json
}

resource "aws_iam_role_policy_attachment" "execution_managed" {
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

data "aws_iam_policy_document" "execution_secrets" {
  statement {
    sid       = "ReadDbSecret"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [var.db_secret_arn]
  }
  statement {
    sid       = "DecryptSecretsAndImages"
    actions   = ["kms:Decrypt"]
    resources = [var.data_kms_key_arn]
  }
}

resource "aws_iam_role_policy" "execution_secrets" {
  name   = "secrets"
  role   = aws_iam_role.execution.id
  policy = data.aws_iam_policy_document.execution_secrets.json
}

# API task role: least privilege, no wildcard actions.
resource "aws_iam_role" "api_task" {
  name               = "${var.name_prefix}-api-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_trust.json
}

data "aws_iam_policy_document" "api_task" {
  statement {
    sid       = "ReportsReadWrite"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${var.reports_bucket_arn}/reports/*"]
  }
  statement {
    sid       = "ModelsRead"
    actions   = ["s3:GetObject"]
    resources = ["${var.models_bucket_arn}/models/*"]
  }
  statement {
    sid       = "ModelsList"
    actions   = ["s3:ListBucket"]
    resources = [var.models_bucket_arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["models/*"]
    }
  }
  statement {
    sid       = "Kms"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [var.data_kms_key_arn]
  }
  statement {
    sid       = "BedrockInvoke"
    actions   = ["bedrock:InvokeModel"]
    resources = var.bedrock_model_arns
  }
  statement {
    sid       = "ModelPromotionApproval"
    actions   = ["states:SendTaskSuccess", "states:SendTaskFailure"]
    resources = [var.retrain_state_machine_arn]
  }
  statement {
    sid       = "AppMetrics"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"] # PutMetricData has no resource-level permissions; scoped by namespace below
    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = ["FraudIntel"]
    }
  }
}

resource "aws_iam_role_policy" "api_task" {
  name   = "api"
  role   = aws_iam_role.api_task.id
  policy = data.aws_iam_policy_document.api_task.json
}

# ---------------------------------------------------------------- Task definitions
# Non-secret configuration only. FRAUDINTEL_LLM_PROVIDER=bedrock and the Postgres storage/checkpointer
# settings assume the AWS provider implementations described in docs/AWS_DESIGN.md (future work).
resource "aws_ecs_task_definition" "api" {
  family                   = "${var.name_prefix}-api"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.api_cpu
  memory                   = var.api_memory
  execution_role_arn       = aws_iam_role.execution.arn
  task_role_arn            = aws_iam_role.api_task.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }

  volume {
    name = "tmp"
  }

  container_definitions = jsonencode([{
    name                   = "api"
    image                  = var.api_image
    essential              = true
    user                   = local.container_user
    readonlyRootFilesystem = true
    portMappings           = [{ containerPort = 8000, protocol = "tcp" }]
    mountPoints            = [{ sourceVolume = "tmp", containerPath = "/tmp", readOnly = false }]
    environment = [
      { name = "FRAUDINTEL_ENV", value = var.environment },
      { name = "FRAUDINTEL_API_HOST", value = "0.0.0.0" },
      { name = "FRAUDINTEL_API_PORT", value = "8000" },
      { name = "FRAUDINTEL_LOG_FORMAT", value = "json" },
      { name = "FRAUDINTEL_LLM_PROVIDER", value = "bedrock" },
      { name = "FRAUDINTEL_EMBEDDING_PROVIDER", value = "bedrock" },
      { name = "FRAUDINTEL_BEDROCK_CHAT_MODEL", value = var.bedrock_chat_model_id },
      { name = "FRAUDINTEL_BEDROCK_EMBED_MODEL", value = var.bedrock_embed_model_id },
      { name = "FRAUDINTEL_DB_HOST", value = var.db_endpoint },
      { name = "FRAUDINTEL_DB_NAME", value = var.db_name },
      { name = "FRAUDINTEL_REPORTS_BUCKET", value = var.reports_bucket_name },
      { name = "FRAUDINTEL_MODELS_BUCKET", value = var.models_bucket_name },
      { name = "FRAUDINTEL_JWT_ISSUER", value = var.jwt_issuer },
      { name = "FRAUDINTEL_JWT_AUDIENCE", value = var.jwt_audience },
    ]
    secrets = [
      { name = "FRAUDINTEL_DB_USER", valueFrom = "${var.db_secret_arn}:username::" },
      { name = "FRAUDINTEL_DB_PASSWORD", valueFrom = "${var.db_secret_arn}:password::" },
    ]
    healthCheck = {
      command     = ["CMD", "python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3).status == 200 else 1)"]
      interval    = 30
      timeout     = 5
      retries     = 3
      startPeriod = 60
    }
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        "awslogs-group"         = local.api_log_group
        "awslogs-region"        = local.region
        "awslogs-stream-prefix" = "api"
      }
    }
  }])
}

resource "aws_ecs_task_definition" "ui" {
  family                   = "${var.name_prefix}-ui"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.ui_cpu
  memory                   = var.ui_memory
  execution_role_arn       = aws_iam_role.execution.arn
  # No task role: the UI needs no AWS permissions (it only calls the API over HTTP).

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "ARM64"
  }

  volume {
    name = "tmp"
  }

  container_definitions = jsonencode([{
    name                   = "ui"
    image                  = var.ui_image
    essential              = true
    user                   = local.container_user
    readonlyRootFilesystem = true
    portMappings           = [{ containerPort = 8501, protocol = "tcp" }]
    mountPoints            = [{ sourceVolume = "tmp", containerPath = "/tmp", readOnly = false }]
    environment = [
      { name = "FRAUDINTEL_ENV", value = var.environment },
      { name = "FRAUDINTEL_API_BASE_URL", value = "http://${aws_lb.api.dns_name}/api/v1" },
      { name = "STREAMLIT_BROWSER_GATHER_USAGE_STATS", value = "false" },
      { name = "STREAMLIT_SERVER_ADDRESS", value = "0.0.0.0" },
      { name = "STREAMLIT_SERVER_PORT", value = "8501" },
      { name = "HOME", value = "/tmp" },
    ]
    healthCheck = {
      command     = ["CMD", "python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health', timeout=3).status == 200 else 1)"]
      interval    = 30
      timeout     = 5
      retries     = 3
      startPeriod = 30
    }
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        "awslogs-group"         = local.ui_log_group
        "awslogs-region"        = local.region
        "awslogs-stream-prefix" = "ui"
      }
    }
  }])
}

# ---------------------------------------------------------------- Internal API ALB
resource "aws_lb" "api" {
  name                       = "${var.name_prefix}-api"
  internal                   = true
  load_balancer_type         = "application"
  subnets                    = var.private_subnet_ids
  security_groups            = [var.security_group_ids.api_alb]
  idle_timeout               = 120 # LLM-backed requests can take tens of seconds
  drop_invalid_header_fields = true
  enable_deletion_protection = var.deletion_protection
}

resource "aws_lb_target_group" "api" {
  name        = "${var.name_prefix}-api"
  port        = 8000
  protocol    = "HTTP"
  target_type = "ip"
  vpc_id      = var.vpc_id

  health_check {
    path                = "/api/v1/health"
    matcher             = "200"
    interval            = 30
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }
}

resource "aws_lb_listener" "api" {
  load_balancer_arn = aws_lb.api.arn
  port              = 80
  protocol          = "HTTP" # private to the VPC; TLS terminates at API Gateway / is a hardening follow-up

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.api.arn
  }
}

# ---------------------------------------------------------------- Public UI ALB (Cognito auth)
resource "aws_lb" "ui" {
  name                       = "${var.name_prefix}-ui"
  internal                   = false
  load_balancer_type         = "application"
  subnets                    = var.public_subnet_ids
  security_groups            = [var.security_group_ids.ui_alb]
  drop_invalid_header_fields = true
  enable_deletion_protection = var.deletion_protection
}

resource "aws_lb_target_group" "ui" {
  name        = "${var.name_prefix}-ui"
  port        = 8501
  protocol    = "HTTP"
  target_type = "ip"
  vpc_id      = var.vpc_id

  stickiness {
    type            = "lb_cookie" # Streamlit sessions are per-task (websocket)
    cookie_duration = 3600
  }

  health_check {
    path    = "/_stcore/health"
    matcher = "200"
  }
}

resource "aws_lb_listener" "ui_http" {
  load_balancer_arn = aws_lb.ui.arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type = "redirect"
    redirect {
      port        = "443"
      protocol    = "HTTPS"
      status_code = "HTTP_301"
    }
  }
}

resource "aws_lb_listener" "ui_https" {
  load_balancer_arn = aws_lb.ui.arn
  port              = 443
  protocol          = "HTTPS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = var.ui_certificate_arn

  default_action {
    type  = "authenticate-cognito"
    order = 1
    authenticate_cognito {
      user_pool_arn              = var.cognito_user_pool_arn
      user_pool_client_id        = var.cognito_ui_client_id
      user_pool_domain           = var.cognito_user_pool_domain
      on_unauthenticated_request = "authenticate"
      scope                      = "openid email"
      session_timeout            = 3600
    }
  }

  default_action {
    type             = "forward"
    order            = 2
    target_group_arn = aws_lb_target_group.ui.arn
  }
}

# ---------------------------------------------------------------- WAF on the public ALB
# (HTTP APIs cannot be associated with WAF; the public entry point that WAF protects is the UI ALB.)
resource "aws_wafv2_web_acl" "ui" {
  count = var.enable_waf ? 1 : 0
  name  = "${var.name_prefix}-ui"
  scope = "REGIONAL"

  default_action {
    allow {}
  }

  rule {
    name     = "aws-common"
    priority = 1
    override_action {
      none {}
    }
    statement {
      managed_rule_group_statement {
        vendor_name = "AWS"
        name        = "AWSManagedRulesCommonRuleSet"
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "aws-common"
      sampled_requests_enabled   = false
    }
  }

  rule {
    name     = "rate-limit"
    priority = 2
    action {
      block {}
    }
    statement {
      rate_based_statement {
        limit              = 1000
        aggregate_key_type = "IP"
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "rate-limit"
      sampled_requests_enabled   = false
    }
  }

  visibility_config {
    cloudwatch_metrics_enabled = true
    metric_name                = "${var.name_prefix}-ui"
    sampled_requests_enabled   = false
  }
}

resource "aws_wafv2_web_acl_association" "ui" {
  count        = var.enable_waf ? 1 : 0
  resource_arn = aws_lb.ui.arn
  web_acl_arn  = aws_wafv2_web_acl.ui[0].arn
}

# ---------------------------------------------------------------- Services
resource "aws_ecs_service" "api" {
  name             = "${var.name_prefix}-api"
  cluster          = aws_ecs_cluster.this.id
  task_definition  = aws_ecs_task_definition.api.arn
  desired_count    = var.api_desired_count
  launch_type      = "FARGATE"
  propagate_tags   = "SERVICE"
  platform_version = "LATEST"

  network_configuration {
    subnets          = var.private_subnet_ids
    security_groups  = [var.security_group_ids.ecs_api]
    assign_public_ip = false
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.api.arn
    container_name   = "api"
    container_port   = 8000
  }

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  lifecycle {
    ignore_changes = [desired_count] # owned by autoscaling
  }

  depends_on = [aws_lb_listener.api]
}

resource "aws_ecs_service" "ui" {
  name             = "${var.name_prefix}-ui"
  cluster          = aws_ecs_cluster.this.id
  task_definition  = aws_ecs_task_definition.ui.arn
  desired_count    = var.ui_desired_count
  launch_type      = "FARGATE"
  propagate_tags   = "SERVICE"
  platform_version = "LATEST"

  network_configuration {
    subnets          = var.private_subnet_ids
    security_groups  = [var.security_group_ids.ecs_ui]
    assign_public_ip = false
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.ui.arn
    container_name   = "ui"
    container_port   = 8501
  }

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  depends_on = [aws_lb_listener.ui_https]
}

# ---------------------------------------------------------------- API autoscaling (1..3)
resource "aws_appautoscaling_target" "api" {
  service_namespace  = "ecs"
  resource_id        = "service/${aws_ecs_cluster.this.name}/${aws_ecs_service.api.name}"
  scalable_dimension = "ecs:service:DesiredCount"
  min_capacity       = var.api_desired_count
  max_capacity       = var.api_max_count
}

resource "aws_appautoscaling_policy" "api_cpu" {
  name               = "${var.name_prefix}-api-cpu"
  policy_type        = "TargetTrackingScaling"
  service_namespace  = aws_appautoscaling_target.api.service_namespace
  resource_id        = aws_appautoscaling_target.api.resource_id
  scalable_dimension = aws_appautoscaling_target.api.scalable_dimension

  target_tracking_scaling_policy_configuration {
    target_value       = 60
    scale_in_cooldown  = 300
    scale_out_cooldown = 60
    predefined_metric_specification {
      predefined_metric_type = "ECSServiceAverageCPUUtilization"
    }
  }
}
