output "cluster_endpoint" {
  value = aws_rds_cluster.this.endpoint
}

output "cluster_arn" {
  value = aws_rds_cluster.this.arn
}

output "database_name" {
  value = aws_rds_cluster.this.database_name
}

output "master_user_secret_arn" {
  description = "RDS-managed Secrets Manager secret holding the master credential"
  value       = aws_rds_cluster.this.master_user_secret[0].secret_arn
}
