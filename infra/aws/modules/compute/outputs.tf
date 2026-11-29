output "ecr_repository_urls" {
  value = { for k, r in aws_ecr_repository.this : k => r.repository_url }
}

output "cluster_name" {
  value = aws_ecs_cluster.this.name
}

output "api_service_name" {
  value = aws_ecs_service.api.name
}

output "ui_service_name" {
  value = aws_ecs_service.ui.name
}

output "api_alb_listener_arn" {
  description = "Integration target for the API Gateway VPC link"
  value       = aws_lb_listener.api.arn
}

output "api_alb_arn_suffix" {
  value = aws_lb.api.arn_suffix
}

output "api_target_group_arn_suffix" {
  value = aws_lb_target_group.api.arn_suffix
}

output "ui_alb_dns_name" {
  description = "Point the UI DNS record (ui_domain_name) at this"
  value       = aws_lb.ui.dns_name
}

output "ui_alb_arn_suffix" {
  value = aws_lb.ui.arn_suffix
}
