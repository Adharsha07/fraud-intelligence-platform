output "api_endpoint" {
  description = "API Gateway endpoint (JWT required except /api/v1/health)"
  value       = module.api_gateway.api_endpoint
}

output "ui_alb_dns_name" {
  description = "Create a DNS record for ui_domain_name pointing here"
  value       = module.compute.ui_alb_dns_name
}

output "ecr_repository_urls" {
  value = module.compute.ecr_repository_urls
}

output "cognito_user_pool_id" {
  value = module.auth.user_pool_id
}

output "bucket_names" {
  value = module.storage.bucket_ids
}

output "state_machines" {
  value = {
    ingest  = module.pipelines.ingest_state_machine_arn
    retrain = module.pipelines.retrain_state_machine_arn
  }
}

output "alarm_topic_arn" {
  value = module.observability.alarm_topic_arn
}
