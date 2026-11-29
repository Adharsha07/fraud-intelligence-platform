# VPC with 2 public subnets (internet-facing UI ALB only) and 2 private subnets (ECS, Lambda, Aurora).
# No NAT gateway: private workloads reach AWS APIs through VPC endpoints.
# COST NOTE: every interface endpoint bills hourly per AZ (see infra/aws/README.md).

data "aws_availability_zones" "available" {
  state = "available"
}

data "aws_region" "current" {}

locals {
  azs = slice(data.aws_availability_zones.available.names, 0, 2)
}

resource "aws_vpc" "this" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = { Name = "${var.name_prefix}-vpc" }
}

resource "aws_subnet" "public" {
  count                   = 2
  vpc_id                  = aws_vpc.this.id
  cidr_block              = cidrsubnet(var.vpc_cidr, 4, count.index)
  availability_zone       = local.azs[count.index]
  map_public_ip_on_launch = false

  tags = { Name = "${var.name_prefix}-public-${local.azs[count.index]}", Tier = "public" }
}

resource "aws_subnet" "private" {
  count             = 2
  vpc_id            = aws_vpc.this.id
  cidr_block        = cidrsubnet(var.vpc_cidr, 4, count.index + 8)
  availability_zone = local.azs[count.index]

  tags = { Name = "${var.name_prefix}-private-${local.azs[count.index]}", Tier = "private" }
}

resource "aws_internet_gateway" "this" {
  vpc_id = aws_vpc.this.id
  tags   = { Name = "${var.name_prefix}-igw" }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.this.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this.id
  }

  tags = { Name = "${var.name_prefix}-public-rt" }
}

resource "aws_route_table_association" "public" {
  count          = 2
  subnet_id      = aws_subnet.public[count.index].id
  route_table_id = aws_route_table.public.id
}

# Private route table: no default route (no NAT). Only the S3 gateway endpoint route.
resource "aws_route_table" "private" {
  vpc_id = aws_vpc.this.id
  tags   = { Name = "${var.name_prefix}-private-rt" }
}

resource "aws_route_table_association" "private" {
  count          = 2
  subnet_id      = aws_subnet.private[count.index].id
  route_table_id = aws_route_table.private.id
}

# ---------------------------------------------------------------- VPC endpoints
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.this.id
  service_name      = "com.amazonaws.${data.aws_region.current.name}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.private.id]

  tags = { Name = "${var.name_prefix}-vpce-s3" }
}

resource "aws_security_group" "endpoints" {
  name        = "${var.name_prefix}-vpce"
  description = "HTTPS from inside the VPC to interface endpoints"
  vpc_id      = aws_vpc.this.id
}

resource "aws_vpc_security_group_ingress_rule" "endpoints_https" {
  security_group_id = aws_security_group.endpoints.id
  description       = "HTTPS from VPC"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = var.vpc_cidr
}

resource "aws_vpc_endpoint" "interface" {
  for_each = toset(var.interface_endpoints)

  vpc_id              = aws_vpc.this.id
  service_name        = "com.amazonaws.${data.aws_region.current.name}.${each.value}"
  vpc_endpoint_type   = "Interface"
  subnet_ids          = aws_subnet.private[*].id
  security_group_ids  = [aws_security_group.endpoints.id]
  private_dns_enabled = true

  tags = { Name = "${var.name_prefix}-vpce-${replace(each.value, ".", "-")}" }
}

# ---------------------------------------------------------------- Security groups
# Rules are explicit and minimal: public ALB -> UI, VPC link -> internal ALB -> API,
# API/Lambda -> Aurora:5432, and HTTPS egress to VPC endpoints / S3 prefix list.

resource "aws_security_group" "ui_alb" {
  name        = "${var.name_prefix}-ui-alb"
  description = "Public UI ALB (HTTPS only)"
  vpc_id      = aws_vpc.this.id
}

resource "aws_security_group" "vpc_link" {
  name        = "${var.name_prefix}-apigw-vpclink"
  description = "API Gateway VPC link ENIs"
  vpc_id      = aws_vpc.this.id
}

resource "aws_security_group" "api_alb" {
  name        = "${var.name_prefix}-api-alb"
  description = "Internal API ALB (reachable only from the VPC link)"
  vpc_id      = aws_vpc.this.id
}

resource "aws_security_group" "ecs_ui" {
  name        = "${var.name_prefix}-ecs-ui"
  description = "Streamlit tasks"
  vpc_id      = aws_vpc.this.id
}

resource "aws_security_group" "ecs_api" {
  name        = "${var.name_prefix}-ecs-api"
  description = "FastAPI + LangGraph tasks"
  vpc_id      = aws_vpc.this.id
}

resource "aws_security_group" "lambda" {
  name        = "${var.name_prefix}-lambda"
  description = "Pipeline Lambdas"
  vpc_id      = aws_vpc.this.id
}

resource "aws_security_group" "db" {
  name        = "${var.name_prefix}-aurora"
  description = "Aurora PostgreSQL"
  vpc_id      = aws_vpc.this.id
}

# Public ALB: 443 (and 80 for redirect) from the internet / allowed CIDRs.
resource "aws_vpc_security_group_ingress_rule" "ui_alb_https" {
  for_each          = toset(var.ui_allowed_cidrs)
  security_group_id = aws_security_group.ui_alb.id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = each.value
}

resource "aws_vpc_security_group_ingress_rule" "ui_alb_http_redirect" {
  for_each          = toset(var.ui_allowed_cidrs)
  security_group_id = aws_security_group.ui_alb.id
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
  cidr_ipv4         = each.value
}

resource "aws_vpc_security_group_egress_rule" "ui_alb_to_ui" {
  security_group_id            = aws_security_group.ui_alb.id
  ip_protocol                  = "tcp"
  from_port                    = 8501
  to_port                      = 8501
  referenced_security_group_id = aws_security_group.ecs_ui.id
}

# The ALB authenticate-cognito action calls Cognito's public token/userInfo endpoints.
resource "aws_vpc_security_group_egress_rule" "ui_alb_to_cognito" {
  security_group_id = aws_security_group.ui_alb.id
  description       = "HTTPS to Cognito IdP endpoints (ALB OIDC auth)"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_ingress_rule" "ui_from_alb" {
  security_group_id            = aws_security_group.ecs_ui.id
  ip_protocol                  = "tcp"
  from_port                    = 8501
  to_port                      = 8501
  referenced_security_group_id = aws_security_group.ui_alb.id
}

# VPC link -> internal API ALB -> API tasks
resource "aws_vpc_security_group_egress_rule" "vpc_link_to_api_alb" {
  security_group_id            = aws_security_group.vpc_link.id
  ip_protocol                  = "tcp"
  from_port                    = 80
  to_port                      = 80
  referenced_security_group_id = aws_security_group.api_alb.id
}

resource "aws_vpc_security_group_ingress_rule" "api_alb_from_vpc_link" {
  security_group_id            = aws_security_group.api_alb.id
  ip_protocol                  = "tcp"
  from_port                    = 80
  to_port                      = 80
  referenced_security_group_id = aws_security_group.vpc_link.id
}

resource "aws_vpc_security_group_egress_rule" "api_alb_to_api" {
  security_group_id            = aws_security_group.api_alb.id
  ip_protocol                  = "tcp"
  from_port                    = 8000
  to_port                      = 8000
  referenced_security_group_id = aws_security_group.ecs_api.id
}

resource "aws_vpc_security_group_ingress_rule" "api_from_alb" {
  security_group_id            = aws_security_group.ecs_api.id
  ip_protocol                  = "tcp"
  from_port                    = 8000
  to_port                      = 8000
  referenced_security_group_id = aws_security_group.api_alb.id
}

# Aurora: 5432 only from API tasks and Lambdas
resource "aws_vpc_security_group_ingress_rule" "db_from_api" {
  security_group_id            = aws_security_group.db.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = aws_security_group.ecs_api.id
}

resource "aws_vpc_security_group_ingress_rule" "db_from_lambda" {
  security_group_id            = aws_security_group.db.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = aws_security_group.lambda.id
}

# Workload egress: HTTPS to VPC endpoints + S3 gateway prefix list, Postgres to Aurora.
locals {
  workload_sgs = {
    ecs_ui  = aws_security_group.ecs_ui.id
    ecs_api = aws_security_group.ecs_api.id
    lambda  = aws_security_group.lambda.id
  }
  db_clients = {
    ecs_api = aws_security_group.ecs_api.id
    lambda  = aws_security_group.lambda.id
  }
}

resource "aws_vpc_security_group_egress_rule" "workload_https_vpc" {
  for_each          = local.workload_sgs
  security_group_id = each.value
  description       = "HTTPS to interface endpoints / internal services"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = var.vpc_cidr
}

resource "aws_vpc_security_group_egress_rule" "workload_https_s3" {
  for_each          = local.workload_sgs
  security_group_id = each.value
  description       = "HTTPS to S3 gateway endpoint"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  prefix_list_id    = aws_vpc_endpoint.s3.prefix_list_id
}

resource "aws_vpc_security_group_egress_rule" "workload_to_db" {
  for_each                     = local.db_clients
  security_group_id            = each.value
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = aws_security_group.db.id
}

# The UI tasks call the internal API ALB directly inside the VPC (no public hop), forwarding the
# user's Cognito access token. The API must therefore validate the JWT itself as well
# (defence in depth; API Gateway's JWT authorizer only covers external callers).
resource "aws_vpc_security_group_egress_rule" "ui_to_api_alb" {
  security_group_id            = aws_security_group.ecs_ui.id
  ip_protocol                  = "tcp"
  from_port                    = 80
  to_port                      = 80
  referenced_security_group_id = aws_security_group.api_alb.id
}

resource "aws_vpc_security_group_ingress_rule" "api_alb_from_ui" {
  security_group_id            = aws_security_group.api_alb.id
  ip_protocol                  = "tcp"
  from_port                    = 80
  to_port                      = 80
  referenced_security_group_id = aws_security_group.ecs_ui.id
}
