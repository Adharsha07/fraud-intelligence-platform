output "bucket_ids" {
  description = "Bucket names by role (raw, policies, models, reports, audit)"
  value       = { for k, b in aws_s3_bucket.this : k => b.id }
}

output "bucket_arns" {
  description = "Bucket ARNs by role"
  value       = { for k, b in aws_s3_bucket.this : k => b.arn }
}
