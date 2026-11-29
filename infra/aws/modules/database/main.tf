# Aurora PostgreSQL Serverless v2: transactions, scores, investigations, audit_log,
# LangGraph PostgresSaver checkpoints and pgvector policy_chunks in ONE cluster.
#
# pgvector is enabled by the application migration, not by Terraform:
#   CREATE EXTENSION IF NOT EXISTS vector;
# audit_log append-only is enforced with DB grants (app role: INSERT/SELECT only on audit_log).
#
# COST NOTE: min_capacity = 0 enables auto-pause (scale to zero) on supported engine versions;
# billed per ACU-hour while resumed + storage + I/O. Verify engine support for 0 ACU before use.

resource "aws_db_subnet_group" "this" {
  name       = "${var.name_prefix}-aurora"
  subnet_ids = var.private_subnet_ids
}

resource "aws_rds_cluster_parameter_group" "this" {
  name        = "${var.name_prefix}-aurora-pg${var.engine_major_version}"
  family      = "aurora-postgresql${var.engine_major_version}"
  description = "fraudintel Aurora PostgreSQL parameters"

  parameter {
    name  = "rds.force_ssl"
    value = "1"
  }

  parameter {
    name  = "log_min_duration_statement"
    value = "1000"
  }
}

resource "aws_rds_cluster" "this" {
  cluster_identifier = "${var.name_prefix}-aurora"
  engine             = "aurora-postgresql"
  engine_mode        = "provisioned" # required for Serverless v2
  engine_version     = var.engine_version
  database_name      = var.database_name

  master_username                     = "fraudintel_admin"
  manage_master_user_password         = true # RDS stores/rotates it in Secrets Manager; never in TF state
  master_user_secret_kms_key_id       = var.kms_key_arn
  iam_database_authentication_enabled = true

  db_subnet_group_name            = aws_db_subnet_group.this.name
  vpc_security_group_ids          = [var.db_security_group_id]
  db_cluster_parameter_group_name = aws_rds_cluster_parameter_group.this.name

  storage_encrypted = true
  kms_key_id        = var.kms_key_arn

  backup_retention_period         = 7
  preferred_backup_window         = "03:00-04:00"
  copy_tags_to_snapshot           = true
  deletion_protection             = var.deletion_protection
  skip_final_snapshot             = false
  final_snapshot_identifier       = "${var.name_prefix}-aurora-final"
  enabled_cloudwatch_logs_exports = ["postgresql"]

  serverlessv2_scaling_configuration {
    min_capacity             = var.min_acu
    max_capacity             = var.max_acu
    seconds_until_auto_pause = var.min_acu == 0 ? var.seconds_until_auto_pause : null
  }
}

resource "aws_rds_cluster_instance" "writer" {
  identifier           = "${var.name_prefix}-aurora-1"
  cluster_identifier   = aws_rds_cluster.this.id
  instance_class       = "db.serverless"
  engine               = aws_rds_cluster.this.engine
  engine_version       = aws_rds_cluster.this.engine_version
  db_subnet_group_name = aws_db_subnet_group.this.name

  performance_insights_enabled = false # extra cost beyond the free retention tier; enable deliberately
  auto_minor_version_upgrade   = true
}
