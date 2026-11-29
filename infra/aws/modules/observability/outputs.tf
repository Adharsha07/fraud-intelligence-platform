output "alarm_topic_arn" {
  value = aws_sns_topic.alarms.arn
}

output "cloudtrail_arn" {
  value = aws_cloudtrail.this.arn
}
