# DESIGN ONLY - NEVER APPLIED. See infra/aws/README.md before touching anything here.

locals {
  name_prefix = "${var.project}-${var.environment}"

  bedrock_chat_model_arn  = "arn:aws:bedrock:${var.region}::foundation-model/${var.bedrock_chat_model_id}"
  bedrock_embed_model_arn = "arn:aws:bedrock:${var.region}::foundation-model/${var.bedrock_embed_model_id}"
}

module "network" {
  source              = "../../modules/network"
  name_prefix         = local.name_prefix
  vpc_cidr            = var.vpc_cidr
  interface_endpoints = var.interface_endpoints
  ui_allowed_cidrs    = var.ui_allowed_cidrs
}

module "security" {
  source      = "../../modules/security"
  name_prefix = local.name_prefix
}

module "storage" {
  source      = "../../modules/storage"
  name_prefix = local.name_prefix
  kms_key_arn = module.security.data_kms_key_arn
}

module "database" {
  source               = "../../modules/database"
  name_prefix          = local.name_prefix
  private_subnet_ids   = module.network.private_subnet_ids
  db_security_group_id = module.network.security_group_ids["db"]
  kms_key_arn          = module.security.data_kms_key_arn
  min_acu              = var.db_min_acu
  max_acu              = var.db_max_acu
  deletion_protection  = var.deletion_protection
}

module "auth" {
  source                = "../../modules/auth"
  name_prefix           = local.name_prefix
  cognito_domain_prefix = var.cognito_domain_prefix
  ui_domain_name        = var.ui_domain_name
}

module "ml" {
  source                     = "../../modules/ml"
  name_prefix                = local.name_prefix
  raw_bucket_arn             = module.storage.bucket_arns["raw"]
  models_bucket_arn          = module.storage.bucket_arns["models"]
  data_kms_key_arn           = module.security.data_kms_key_arn
  enable_serverless_endpoint = var.enable_sagemaker_endpoint
}

module "pipelines" {
  source                   = "../../modules/pipelines"
  name_prefix              = local.name_prefix
  environment              = var.environment
  private_subnet_ids       = module.network.private_subnet_ids
  lambda_security_group_id = module.network.security_group_ids["lambda"]
  pipeline_image_uri       = var.pipeline_image_uri
  bucket_ids               = module.storage.bucket_ids
  bucket_arns              = module.storage.bucket_arns
  data_kms_key_arn         = module.security.data_kms_key_arn
  logs_kms_key_arn         = module.security.logs_kms_key_arn
  log_retention_days       = var.log_retention_days
  db_endpoint              = module.database.cluster_endpoint
  db_name                  = module.database.database_name
  db_secret_arn            = module.database.master_user_secret_arn
  model_package_group_name = module.ml.model_package_group_name
  model_package_group_arn  = module.ml.model_package_group_arn
  training_role_arn        = module.ml.training_role_arn
  training_image_uri       = var.training_image_uri
  bedrock_embed_model_id   = var.bedrock_embed_model_id
  bedrock_embed_model_arn  = local.bedrock_embed_model_arn
  enable_retrain_schedule  = var.enable_retrain_schedule
}

module "compute" {
  source                    = "../../modules/compute"
  name_prefix               = local.name_prefix
  environment               = var.environment
  vpc_id                    = module.network.vpc_id
  public_subnet_ids         = module.network.public_subnet_ids
  private_subnet_ids        = module.network.private_subnet_ids
  security_group_ids        = module.network.security_group_ids
  data_kms_key_arn          = module.security.data_kms_key_arn
  logs_kms_key_arn          = module.security.logs_kms_key_arn
  log_retention_days        = var.log_retention_days
  api_image                 = var.api_image
  ui_image                  = var.ui_image
  api_desired_count         = var.api_desired_count
  api_max_count             = var.api_max_count
  enable_waf                = var.enable_waf
  deletion_protection       = var.deletion_protection
  ui_certificate_arn        = var.ui_certificate_arn
  cognito_user_pool_arn     = module.auth.user_pool_arn
  cognito_ui_client_id      = module.auth.ui_client_id
  cognito_user_pool_domain  = module.auth.user_pool_domain
  jwt_issuer                = module.auth.issuer_url
  jwt_audience              = module.auth.ui_client_id
  db_endpoint               = module.database.cluster_endpoint
  db_name                   = module.database.database_name
  db_secret_arn             = module.database.master_user_secret_arn
  reports_bucket_arn        = module.storage.bucket_arns["reports"]
  reports_bucket_name       = module.storage.bucket_ids["reports"]
  models_bucket_arn         = module.storage.bucket_arns["models"]
  models_bucket_name        = module.storage.bucket_ids["models"]
  bedrock_model_arns        = [local.bedrock_chat_model_arn, local.bedrock_embed_model_arn]
  bedrock_chat_model_id     = var.bedrock_chat_model_id
  bedrock_embed_model_id    = var.bedrock_embed_model_id
  retrain_state_machine_arn = module.pipelines.retrain_state_machine_arn
}

module "api_gateway" {
  source                     = "../../modules/api_gateway"
  name_prefix                = local.name_prefix
  private_subnet_ids         = module.network.private_subnet_ids
  vpc_link_security_group_id = module.network.security_group_ids["vpc_link"]
  alb_listener_arn           = module.compute.api_alb_listener_arn
  jwt_issuer                 = module.auth.issuer_url
  jwt_audiences              = [module.auth.ui_client_id]
  logs_kms_key_arn           = module.security.logs_kms_key_arn
  log_retention_days         = var.log_retention_days
}

module "observability" {
  source             = "../../modules/observability"
  name_prefix        = local.name_prefix
  logs_kms_key_arn   = module.security.logs_kms_key_arn
  alarm_emails       = var.alarm_emails
  api_gateway_id     = module.api_gateway.api_id
  api_alb_arn_suffix = module.compute.api_alb_arn_suffix
  state_machine_arns = {
    ingest  = module.pipelines.ingest_state_machine_arn
    retrain = module.pipelines.retrain_state_machine_arn
  }
  lambda_function_names = module.pipelines.lambda_function_names
  audit_bucket_id       = module.storage.bucket_ids["audit"]
  audit_bucket_arn      = module.storage.bucket_arns["audit"]
  monthly_budget_usd    = var.monthly_budget_usd
}
