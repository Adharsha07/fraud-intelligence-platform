# infra/aws: Terraform reference design

> ## NEVER APPLIED. DESIGN ONLY. COSTS MONEY.
>
> **None of this has been provisioned. Do not run `terraform plan` or `terraform apply`.**
> Applying it would create billable AWS resources: fixed monthly charges (ALBs, Fargate tasks, VPC interface
> endpoints, KMS keys, WAF, Secrets Manager, Aurora while resumed) plus **usage-based charges with no hard cap**
> (Bedrock tokens, Lambda, Step Functions, API Gateway, SageMaker training, data transfer, CloudWatch).
>
> Running it requires **explicit user approval** after the **7-point cost escalation in
> [`docs/COST_REPORT.md`](../../docs/COST_REPORT.md) §5.2** is re-done with current prices (AWS Pricing Calculator,
> dated) and reviewed by cost-controller. The approved project budget is **$0**. AWS is design-only (ADR-012).
>
> No AWS credentials, account IDs, ARNs or secrets are in this directory. Keep it that way.

## What is allowed

| Command | Allowed? | Notes |
|---|---|---|
| `terraform fmt -check -recursive` | Yes | Offline. Also `make tf-fmt` (skips if terraform is not installed) |
| `terraform init -backend=false` | Yes | Downloads the AWS provider from the public registry (free). No credentials |
| `terraform validate` | Yes | Offline, after `init -backend=false` |
| `terraform plan` | **No** | Needs AWS credentials and reads a real account |
| `terraform apply` / `destroy` / `import` | **No** | Creates/changes billable resources |
| Remote state (S3 / HCP Terraform) | **No** | A state bucket is a billable resource; HCP needs an account |

```bash
# Only these, from infra/aws/environments/dev:
terraform fmt -check -recursive ../..
terraform init -backend=false
terraform validate
```

Status in this repo: Terraform CLI was **not installed** when this was written, so `fmt` and `validate` have
**not been run**. The HCL was written by hand and syntax-checked with a parser only (see the T14 report).

## Layout

```
infra/aws/
├── README.md
├── environments/dev/            # root module: versions, providers (no creds), local backend, variables, wiring
│   └── terraform.tfvars.example # placeholders only (tfvars are git-ignored)
└── modules/
    ├── network/        # VPC, 2 public + 2 private subnets, NO NAT, S3 gateway + interface endpoints, SGs
    ├── security/       # KMS CMKs (data, logs), Secrets Manager shell (no values)
    ├── storage/        # S3: raw (raw/, quarantine/, training/), policies, models, reports, audit (Object Lock)
    ├── database/       # Aurora PostgreSQL Serverless v2 (0-2 ACU), RDS-managed master secret, pgvector via migration
    ├── auth/           # Cognito user pool (MFA, admin-created users), groups investigator/compliance/admin
    ├── compute/        # ECR, ECS Fargate (ARM64) api + ui, public UI ALB (Cognito auth + WAF), internal API ALB
    ├── api_gateway/    # HTTP API + VPC link -> internal ALB, Cognito JWT authorizer, throttling, access logs
    ├── ml/             # SageMaker model package group, training role, optional serverless endpoint (off)
    ├── pipelines/      # Lambdas (one image), Step Functions ingest + retrain (task-token human approval), EventBridge
    │   └── sfn/*.asl.json
    └── observability/  # SNS alarms, CloudWatch alarms, CloudTrail -> audit bucket, AWS Budget (alerts only)
```

## Local to AWS mapping (summary; full table in `docs/AWS_DESIGN.md` §3)

| Local | AWS (this Terraform) |
|---|---|
| `data/app.db`, `data/checkpoints.db`, `policy_chunks` | Aurora PostgreSQL Serverless v2 (+ `PostgresSaver`, pgvector) |
| `data/raw/*.csv`, `reports/generated/`, `artifacts/models/` | S3 buckets (SSE-KMS, versioned, BPA, TLS-only) |
| CLI `ingest` / `score-all` / `index-policies` | Lambda container functions + Step Functions `ingest` + EventBridge |
| CLI `train` / `retrain` + `registry.json` | Step Functions `retrain` -> SageMaker training job -> Model Registry -> **human approval** -> promote |
| FastAPI + LangGraph (`interrupt()`) | ECS Fargate `api` behind internal ALB + API Gateway HTTP API |
| Streamlit | ECS Fargate `ui` behind public ALB with Cognito login |
| `X-API-Key` | Cognito JWT (API Gateway authorizer + in-app validation) |
| Ollama `llama3.2:3b` / `nomic-embed-text` | Bedrock small chat model / Titan Text Embeddings V2 (requires re-index) |

### Human approval with Step Functions task tokens

`retrain.asl.json`: `ExportTrainingData -> Train (createTrainingJob.sync) -> EvaluateAndRegister -> IsBetter ->
WaitForHumanApproval (lambda:invoke.waitForTaskToken, 7-day timeout) -> Approved? -> PromoteModel`.
The `request_approval` Lambda stores the task token (Aurora) and notifies admins. An `admin` decides in the UI and the
API calls `SendTaskSuccess {approved, approver}` or `SendTaskFailure(error="Rejected")`. The API task role may only call
these two actions on the retrain state machine. Investigation approval stays in LangGraph (`interrupt()` + `PostgresSaver`),
the recommended path in `docs/AWS_DESIGN.md`. The same task-token pattern could replace it if each graph node became a Lambda.

## Deviations from `docs/AWS_DESIGN.md` (for architect review)

1. **No CloudFront.** The design shows CloudFront + WAF in front. Here WAF attaches to the public UI ALB, which is simpler and has fewer fixed costs.
2. **WAF is not on API Gateway.** HTTP APIs cannot be associated with WAF (REST APIs only). The API is protected by the JWT authorizer, throttling and the private ALB.
3. **The UI calls the internal API ALB directly** inside the VPC, forwarding the user's token. So the API must validate JWTs itself too, not only at API Gateway.
4. Layout uses `environments/dev` + `modules/` (as T14 requested) instead of a flat root. The modules are as in §6.

## Known gaps / to verify at deploy time (not verifiable offline)

- Aurora `min_capacity = 0` (auto-pause) depends on the engine version. `16.6` is assumed and must be checked.
- Bedrock model IDs and regional availability, including whether an **inference profile** ARN is needed (e.g. `us.amazon.nova-micro-v1:0`). The IAM `bedrock:InvokeModel` resources must match.
- The `states:SendTaskSuccess` resource-level scoping to a state machine ARN must be confirmed in the Step Functions IAM reference.
- Without a NAT gateway, the API cannot fetch Cognito JWKS from the internet. Provide JWKS via config/SSM at deploy time, or use a `cognito-idp` endpoint if supported.
- Several application pieces this config references do not exist yet (future work): `BedrockLLM`/`BedrockEmbedder`, Postgres
  repos/`PostgresSaver`, S3 report writer, JWT auth, the `fraudintel.aws.handlers.*` Lambda handlers, and Dockerfiles.
- Images are built from this repo and pushed to ECR, so applying needs two phases (ECR first). Images must be pinned by digest.
- GuardDuty, AWS Config, Security Hub and Macie are account-level and not included. Each has its own charges.
- ALB access logs and internal-ALB TLS are hardening follow-ups.

## Cost flags (indicative, unverified; see `docs/COST_REPORT.md` §5)

Always-on items while deployed: 2 ALBs, 1 to 2 Fargate tasks, 8 interface endpoints x 2 AZs (each billed hourly), WAF ACL + rules,
2 KMS keys, Secrets Manager secrets, Aurora (when not paused) and storage, multi-region CloudTrail (the first management-event trail is free; data events are not enabled).
Usage-based: Bedrock tokens, Lambda, Step Functions transitions, API Gateway requests, SageMaker training jobs, CloudWatch logs/metrics/alarms, and data transfer.
Guards built in: `db_max_acu = 2`, `api_max_count`, API throttling (10 rps), SageMaker endpoint **off**, scheduled retrain **off**,
`allowed_account_ids` provider guard, and a $10 budget with alerts at 10/50/100%. **Budgets alert only. They do not stop spend.**

## Teardown (only relevant if a deployment is ever approved)

`deletion_protection = true` on Aurora and the ALBs, Cognito `deletion_protection = ACTIVE`, and S3 `force_destroy = false` with Object Lock
on the audit bucket. A teardown therefore needs those flags flipped first (an approved change), then `terraform destroy`. Object-Locked
audit objects remain until their retention expires. Plan for that storage cost.
