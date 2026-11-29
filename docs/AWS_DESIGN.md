# AWS Target Architecture (DESIGN ONLY)

Owner: solution-architect · Status: v1 (T01)

> **NOTHING IN THIS DOCUMENT IS PROVISIONED.** The Terraform under `infra/aws/` is written for review only and must
> **never** be run with `terraform plan` (which needs AWS credentials) or `terraform apply`. No AWS account, credentials or remote state are used.
> `terraform fmt` and `terraform validate` (offline after `terraform init -backend=false`) are the only permitted commands. Under the project's
> $0 policy, deploying this design needs explicit user approval after a cost review by cost-controller.

## 1. Design goals
- Map each local component to a managed AWS equivalent with the **smallest code change**. The `fraudintel` package keeps its Protocols
  (`LLMProvider`, `EmbeddingProvider`, `VectorStore`, repos, checkpointer) and gains AWS implementations selected by config.
- Single region, single account, private networking, encryption everywhere, least-privilege IAM.
- MVP-sized: no Kubernetes, no streaming stack. Batch pipelines run on Step Functions, and the online API runs on ECS Fargate.

## 2. Architecture diagram

```mermaid
flowchart TB
    User((Investigator)) --> CF[CloudFront + WAF]
    CF --> ALB[ALB - private UI]
    CF --> APIGW[API Gateway HTTP API<br/>JWT authorizer]
    COG[Cognito User Pool<br/>groups: investigator, compliance, admin] -. JWT .-> APIGW
    COG -. OIDC login .-> ALB

    subgraph VPC["VPC (private subnets, 2 AZs)"]
        ALB --> UI[ECS Fargate: Streamlit UI]
        APIGW -- VPC Link --> API[ECS Fargate: FastAPI + LangGraph<br/>PostgresSaver checkpointer]
        UI -- internal ALB / VPC Link --> APIGW
        API --> AUR[(Aurora PostgreSQL Serverless v2<br/>transactions, scores, investigations,<br/>audit_log, langgraph checkpoints,<br/>pgvector policy_chunks)]
        API --> SME[SageMaker Serverless Inference<br/>fraud model endpoint]
        API -- VPC endpoint --> BR[Amazon Bedrock<br/>LLM + Titan Text Embeddings v2]
        API --> S3R[(S3: reports)]
    end

    subgraph Pipelines["Batch pipelines (Step Functions)"]
        EB[EventBridge schedule / S3 event] --> SF1[SFN: ingest]
        SF1 --> LIN[Lambda: validate + load<br/>pydantic Transaction] --> AUR
        LIN --> S3Q[(S3: quarantine/ rejected)]
        EB --> SF2[SFN: retrain]
        SF2 --> SMT[SageMaker Training Job<br/>sklearn/XGBoost container] --> S3M[(S3: model artifacts)]
        SMT --> MR[SageMaker Model Registry<br/>approve -> deploy]
        MR --> SME
        S3P[(S3: policies/)] --> LIDX[Lambda: index policies<br/>chunk + Titan embed] --> AUR
    end

    S3RAW[(S3: raw landing zone)] --> EB
    API --> CW[CloudWatch Logs / Metrics / Alarms<br/>X-Ray]
    KMS[KMS CMKs] -. encrypts .-> AUR & S3R & S3M & S3RAW & S3P & CW
    SM[Secrets Manager<br/>DB creds] -.-> API
    CT[CloudTrail + Config] -.-> Audit[(S3: audit logs, Object Lock)]
```

## 3. Local to AWS mapping

| Local component | AWS service | Notes / code change |
|---|---|---|
| `data/raw/*.csv` | **S3** raw landing bucket (`raw/`, `quarantine/`) | Versioned, KMS-encrypted, lifecycle to Glacier after 90 days |
| `data.ingest` (CLI) | **Lambda** (container image, same package) triggered by S3 event or Step Functions; **Glue** only if files exceed Lambda limits (≥ 15 min / 10 GB) | Same `validate_records()`; rejected rows go to `quarantine/` with an error report |
| `data/app.db` (SQLite) | **Aurora PostgreSQL Serverless v2** | New `storage` backend implementing the same repo interfaces (psycopg). DynamoDB was considered for audit_log, but one Aurora DB keeps it simple. Audit is append-only through DB grants (INSERT/SELECT only) |
| `data/checkpoints.db` (SqliteSaver) | Aurora through **`langgraph-checkpoint-postgres` `PostgresSaver`** | Swap the checkpointer only. State is already JSON-serialisable |
| `policy_chunks` + NumPy store | **Aurora pgvector** (recommended) or **OpenSearch Serverless** vector collection | pgvector reuses the same DB. OpenSearch Serverless has a minimum OCU charge even when idle, so it is only worth it at a larger corpus |
| `ml.train` / `retrain` | **SageMaker Training Job** (sklearn or XGBoost framework container) orchestrated by **Step Functions** | Same `train()` entrypoint. Metrics JSON is written to S3 and the Model Registry |
| `artifacts/models/registry.json` | **SageMaker Model Registry** (model package group, approval status) | `if_better` promotion becomes a Step Functions Choice state plus manual approval |
| `FraudScorer` in-process | Option A (MVP): keep in-process in the ECS API (model loaded from S3). Option B: **SageMaker Serverless Inference** endpoint | Option A is cheaper and simpler. B decouples model deploys. The `FraudScorer` interface stays unchanged |
| Ollama `llama3.2:3b` | **Amazon Bedrock** (a small model such as Amazon Nova Lite / Micro or Claude Haiku, chosen at deploy time) | New `BedrockLLM(LLMProvider)` using the Converse API with a JSON tool schema for structured output. Bedrock Guardrails is optional |
| Ollama `nomic-embed-text` | **Bedrock Titan Text Embeddings V2** (dim 512) | New `BedrockEmbedder`. Requires a re-index (different vector space). Index metadata detects the mismatch |
| TemplateLLM / BM25 fallback | Unchanged | Still used when Bedrock is throttled or unavailable |
| LangGraph + `interrupt()` in FastAPI BackgroundTasks | **LangGraph on ECS Fargate** (recommended). Alternative: **Step Functions** with `.waitForTaskToken` for human approval | Recommended path: reuse the graph unchanged and run long runs through SQS + a worker task if latency grows. Step Functions alternative: each node becomes a Lambda, and `human_review` stores the task token in Aurora; `POST /decision` calls `SendTaskSuccess` |
| FastAPI (uvicorn) | **ECS Fargate** service behind **API Gateway HTTP API** (VPC Link) | 0.5 vCPU / 1 GB task, autoscaling 1 to 3 |
| `X-API-Key` | **Cognito** user pool + API Gateway JWT authorizer; groups map to roles (investigator can decide, compliance can read the audit) | Analyst identity is taken from JWT `sub`/`email` instead of the request body |
| Streamlit | **ECS Fargate** behind **ALB** with Cognito OIDC auth action | Calls the API with the user's token |
| `reports/generated/*.md` | **S3** reports bucket (KMS, presigned URLs, Object Lock optional) | `write_report` gains an S3 writer |
| `.env` / API key | **Secrets Manager** (DB credentials, rotation) + **SSM Parameter Store** (non-secret config) | Injected as ECS task secrets |
| stdlib logging | **CloudWatch Logs** (JSON format), metrics, alarms; **X-Ray** / ADOT tracing | `FRAUDINTEL_LOG_FORMAT=json` |
| Disk encryption | **KMS** CMKs per data domain | |
| n/a | **CloudTrail**, **AWS Config**, **GuardDuty**, **WAF** | Governance and compliance |

## 4. Key flows on AWS
1. **Ingest**: file lands in S3 `raw/`, an EventBridge rule starts SFN `ingest`. The Lambda validates and loads valid rows into Aurora, writes rejected rows to `quarantine/` and a report to S3, then batch-scores the new rows.
2. **Retrain** (weekly schedule or manual): SFN starts a training job, evaluates the metrics, and the Choice state checks `pr_auc ≥ current - tolerance`. On success it registers the model package as `PendingManualApproval`. A human approves, and then it deploys or updates the S3 pointer.
3. **Investigate**: UI, API Gateway (JWT), ECS API. LangGraph runs to `interrupt`, and the checkpoint is stored in Aurora. The analyst decides, the graph resumes, the report goes to S3 and the audit row is written.
4. **Policy index**: a policy uploaded to S3 `policies/` triggers the Lambda to chunk, embed (Titan) and upsert into pgvector.

## 5. Security and compliance notes
- **Network**: ECS, Aurora and Lambdas sit in private subnets. There are no NAT gateways where avoidable: VPC endpoints for S3 (gateway), Bedrock runtime, Secrets Manager,
  ECR, CloudWatch Logs and SageMaker runtime. Security groups allow only ALB/VPC-Link to ECS and ECS/Lambda to Aurora on 5432.
- **Identity**: Cognito with MFA. Roles are scoped as follows: `investigator` can start investigations and decide, `compliance` can read the audit log and reports, `admin` can retrain and index.
  Every human decision records the JWT subject.
- **IAM**: one task role per service, scoped to specific bucket prefixes, specific Bedrock model ARNs, and `sagemaker:InvokeEndpoint` on one endpoint.
  No wildcard `*` actions. Permission boundaries apply to CI roles.
- **Encryption**: KMS CMKs for S3 (SSE-KMS, bucket keys), Aurora storage, CloudWatch Logs and Secrets. TLS 1.2+ everywhere. S3 Block Public Access is on at account level.
- **Data protection**: Bedrock does not use prompts for training (per AWS service terms; to be re-verified at deploy time). There is still no real PII in this
  project. For real deployments, tokenise PAN/PII before it reaches the LLM, and use Macie on S3.
- **Prompt injection**: the same mitigations as local (fencing, sanitising, no tools, deterministic action, human approval), plus Bedrock
  Guardrails (optional) and S3 `policies/` write access restricted to the `admin` role.
- **Audit and retention**: append-only `audit_log` (DB grants), CloudTrail to an Object-Lock S3 bucket, and report retention per policy
  (e.g. 7 years for fraud case files, configurable lifecycle).
- **Compliance alignment (indicative, not certified)**: PCI DSS scope reduction (no PAN stored; synthetic IDs), SOC 2-style logging,
  GDPR/data residency through single-region deployment. Model risk management (SR 11-7-style): versioned models, metrics, approval gates.
- **Resilience**: Aurora multi-AZ (reader optional), ECS across 2 AZs, S3 versioning. RPO/RTO targets are out of scope for the MVP.

## 6. Terraform module layout (`infra/aws/`, for devops task T11)

```
infra/aws/
├── README.md                    # "DESIGN ONLY - NEVER APPLIED" banner, allowed commands (fmt, init -backend=false, validate)
├── versions.tf                  # terraform >= 1.6; aws provider ~> 5.x (pinned)
├── providers.tf                 # provider "aws" { region = var.region } ; NO credentials, NO assume_role
├── backend.tf                   # intentionally local / commented-out S3 backend example (creating a state bucket costs money)
├── variables.tf                 # project, env, region, vpc_cidr, bedrock_model_id, embed_model_id, ui_image, api_image, ...
├── main.tf                      # wires modules
├── outputs.tf
├── terraform.tfvars.example     # placeholders only (no account IDs, no secrets)
└── modules/
    ├── network/                 # VPC, 2x private + 2x public subnets, VPC endpoints (S3, ECR, logs, secretsmanager, bedrock-runtime, sagemaker-runtime), SGs
    ├── security/                # KMS keys (data, logs), Secrets Manager secret shells (no values), IAM roles/policies per service
    ├── storage/                 # S3 buckets: raw, quarantine, policies, models, reports, audit (versioning, SSE-KMS, BPA, lifecycle)
    ├── database/                # Aurora PostgreSQL Serverless v2 cluster (min ACU 0 or 0.5), parameter group, pgvector note, subnet group
    ├── auth/                    # Cognito user pool, app clients, groups (investigator, compliance, admin)
    ├── compute/                 # ECR repos, ECS cluster, task defs + services (api, ui), ALB (+ Cognito auth), autoscaling
    ├── api_gateway/             # HTTP API, VPC Link, JWT authorizer (Cognito), routes -> ALB/NLB, throttling, WAF association
    ├── ml/                      # SageMaker model package group, training job role, (optional) serverless endpoint config
    ├── pipelines/               # Lambda functions (ingest, index_policies) from container images, Step Functions state machines (ingest, retrain), EventBridge rules
    └── observability/           # CloudWatch log groups (KMS, retention), alarms (5xx, latency, failed investigations, SFN failures), dashboards, CloudTrail
```

Conventions: every resource is tagged `{project, env, owner, cost-center="none-design-only"}`. Every module has `variables.tf`, `main.tf` and `outputs.tf`.
No hard-coded ARNs or account IDs (use `data "aws_caller_identity"` only inside modules, which is never evaluated because nothing is planned). Step Functions
definitions live as `templatefile()` JSON in `modules/pipelines/sfn/*.asl.json`.

## 7. Indicative cost note (NOT PROVISIONED, NOT VERIFIED)

**Nothing is provisioned, and the current cost is $0.** If this design were ever deployed, it would incur recurring charges. The following are
**rough, unverified orders of magnitude** for a minimal single-environment demo. Before any decision, re-check them with the AWS Pricing Calculator and send them to
cost-controller and the user (7-point cost report):

| Item | Cost driver | Indicative exposure |
|---|---|---|
| Aurora PostgreSQL Serverless v2 | ACU-hours + storage | Main fixed cost unless it scales to 0 ACU when idle; tens of USD/month at small, steady usage |
| ECS Fargate (API + UI, 2 small tasks 24/7) | vCPU/GB-hours | Roughly tens of USD/month |
| ALB + API Gateway + WAF | hourly LB + requests + WAF rules | ALB and WAF carry fixed monthly charges |
| NAT Gateway (if used) | hourly + per-GB | Avoided by design through VPC endpoints, but **interface endpoints also bill hourly per AZ** |
| Bedrock LLM + embeddings | per token | Usage-based. Set budgets and alarms, and cap max tokens per investigation |
| SageMaker training / serverless inference | per job-second / per request | Small for occasional retrains. Option A (in-process scoring) avoids the endpoint |
| OpenSearch Serverless (alternative only) | minimum OCUs even when idle | Avoided by choosing pgvector |
| S3, CloudWatch, KMS, Secrets Manager, Cognito | storage/requests, per key, per secret, MAU | Small but non-zero (KMS and Secrets have per-unit monthly fees) |

Free alternatives exist and are already implemented locally: the entire platform runs on the laptop at $0. AWS Budgets with alerts,
plus a teardown runbook, would be prerequisites for any approved deployment.
