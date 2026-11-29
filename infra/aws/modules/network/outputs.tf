output "vpc_id" {
  value = aws_vpc.this.id
}

output "public_subnet_ids" {
  value = aws_subnet.public[*].id
}

output "private_subnet_ids" {
  value = aws_subnet.private[*].id
}

output "security_group_ids" {
  description = "Security groups by role"
  value = {
    ui_alb   = aws_security_group.ui_alb.id
    api_alb  = aws_security_group.api_alb.id
    vpc_link = aws_security_group.vpc_link.id
    ecs_ui   = aws_security_group.ecs_ui.id
    ecs_api  = aws_security_group.ecs_api.id
    lambda   = aws_security_group.lambda.id
    db       = aws_security_group.db.id
  }
}
