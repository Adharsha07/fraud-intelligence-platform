# Cost Report — Agentic AI Fraud Detection & Risk Intelligence Platform

Owner: cost-controller · Task: T02 (initial assessment) · Date checked: 2026-11-26
Approved additional budget: **$0** · Run mode: unattended (nothing can be approved during this run)

> Note: the factory template `~/.claude/factory/templates/COST_REPORT.md` could not be read (permission denied), so this report uses the standard cost-controller structure.

## 1. Summary

| Item | Value |
|---|---|
| Total additional cost of the local MVP | **$0** |
| Total additional cost if AWS is provisioned | **PAID / uncertain**: indicative floor of about $200–$550+/month while resources run, plus usage-based charges (see section 5). **Not approved. Design only.** |
| Items that need user approval | AWS provisioning (all services), any GitHub publication |
| Recommended chat model | **`llama3.2:3b`** (Llama 3.2 Community License, commercial use allowed). Avoid `qwen2.5:3b` (Qwen Research License, non-commercial only). |

Verdict key: FREE · FREE_WITH_LIMITS · COST_UNCERTAIN · PAID.

## 2. Local software stack

All packages come from PyPI at no cost. Licences below are the projects' declared licences. Python packages marked "(declared)" were not individually re-fetched this session; re-check them in the security/licence audit (`pip-licenses` works offline against the venv).

| Component | Verdict | Licence | Notes / hidden cost |
|---|---|---|---|
| Python 3.11 | FREE | PSF-2.0 | Already installed. |
| pip | FREE | MIT (declared) | PyPI downloads are free. |
| FastAPI | FREE | MIT (declared) | |
| uvicorn | FREE | BSD-3-Clause (declared) | |
| pydantic | FREE | MIT (declared) | Do not enable pydantic Logfire (a paid SaaS tier exists). It is not needed. |
| SQLite (stdlib `sqlite3`) | FREE | Public domain | Local file DB. |
| pandas | FREE | BSD-3-Clause (declared) | |
| numpy | FREE | BSD-3-Clause (declared) | |
| scikit-learn | FREE | BSD-3-Clause (declared) | |
| XGBoost | FREE | Apache-2.0 (declared) | Needs libomp on macOS. |
| LightGBM | FREE | MIT (declared) | Needs libomp on macOS. |
| SHAP | FREE | MIT (declared) | Pulls in numba/llvmlite (BSD-2). |
| matplotlib | FREE | Matplotlib licence (PSF-style, BSD-compatible) (declared) | |
| plotly | FREE | MIT (declared) | Do not use Plotly Chart Studio or Dash Enterprise (paid). Plotting offline is free. |
| Streamlit (OSS) | FREE | Apache-2.0 (declared) | Run locally only. Hosting on Streamlit Community Cloud is free but counts as publication, so it needs approval. Set `browser.gatherUsageStats=false`. |
| ChromaDB (local `PersistentClient`) | FREE | Apache-2.0 (declared) | Do not use Chroma Cloud (paid). Set `ANONYMIZED_TELEMETRY=False`. |
| LangGraph | FREE | MIT (declared) | Library only. Do not use LangGraph Platform/Cloud or LangSmith (paid tiers). Keep `LANGCHAIN_TRACING_V2`/`LANGSMITH_TRACING` unset and no `LANGSMITH_API_KEY`. |
| langgraph-checkpoint-sqlite | FREE | MIT (declared) | Local checkpointing. |
| langchain-core | FREE | MIT (declared) | |
| langchain-ollama / `ollama` Python client | FREE | MIT (declared) | Talks to local `localhost:11434` only. |
| httpx | FREE | BSD-3-Clause (declared) | |
| pytest | FREE | MIT (declared) | |
| ruff | FREE | MIT (declared) | |
| Homebrew `libomp` | FREE | Apache-2.0 with LLVM exception (declared) | `brew install libomp`, no account needed. |
| Ollama (local runtime) | FREE | MIT (declared) | Use local models only. Do **not** pull or run `*-cloud` model tags or sign in to Ollama cloud/Turbo, which have paid or quota tiers. |

## 3. Model weights (pulled through Ollama, run locally)

| Model | Verdict | Licence (verified 2026-11-26) | Size | Assessment |
|---|---|---|---|---|
| `llama3.2:3b` | FREE | Llama 3.2 Community License, plus the Acceptable Use Policy | 2.0 GB, Q4_K_M | Commercial use is allowed below 700M MAU. Distributing the materials or a product containing them requires a licence copy, a "Notice" file and visible **"Built with Llama"**. **Recommended.** |
| `qwen2.5:3b` | FREE_WITH_LIMITS (licence-restricted) | **Qwen Research License** (not Apache). Ollama's readme says all Qwen2.5 sizes except 3B and 72B are Apache-2.0. | 1.9 GB, Q4_K_M | Non-commercial only, defined as "research or evaluation purposes only". Commercial use needs a separate licence from Alibaba. It also requires a Notice file and "Built with Qwen" for derived models. Governed by PRC law. A portfolio demo probably counts as evaluation, but that is ambiguous if the portfolio is used to market paid services. **Not recommended.** |
| `nomic-embed-text` (v1.5) | FREE | Apache-2.0 (HF model card) | 274 MB | Clean. |
| Alternative: `qwen2.5:1.5b` | FREE | Apache-2.0 (per Ollama readme) | ~1 GB | Fallback if a fully Apache-licensed chat model is wanted, at lower quality. |

**Recommendation:** use `llama3.2:3b` as the chat model. The repo should not redistribute weights: the user pulls them with `ollama pull`. The README should still say "Built with Llama", link the Llama 3.2 Community License and AUP, and include the Notice line: *"Llama 3.2 is licensed under the Llama 3.2 Community License, Copyright © Meta Platforms, Inc. All Rights Reserved."* Disk cost is about 2.3 GB for the chat and embedding models. On 8 GB RAM, load one model at a time and unload it with `ollama stop` when finished.

## 4. Data and documents

| Source | Verdict | Licence | Notes |
|---|---|---|---|
| **Self-generated synthetic transactions** | FREE | Project's own licence | **Recommended.** No account, no licence obligations, no real personal data, reproducible by seed. |
| Self-authored synthetic policy/compliance docs | FREE | Project's own licence | Recommended. Mark them clearly as fictional. |
| Kaggle "Credit Card Fraud Detection" (mlg-ulb) | FREE_WITH_LIMITS | Reported as ODC DbCL v1.0 (secondary source; the Kaggle page did not render, so this is unverified) | Needs a free Kaggle account/API token to download, which is a sign-up. The features are PCA-anonymised V1–V28, which suits the agentic history workflow poorly. Not recommended. |
| PaySim (Kaggle `ealaxi/paysim1`) | COST_UNCERTAIN (licence unverified) | Possibly CC BY-SA 4.0 (unverified). ShareAlike would affect redistributing derived data. | Needs a Kaggle account. Citation of Lopez-Rojas et al. 2016 is requested. Not recommended. |

## 5. AWS (design only, never provisioned)

**Verdict: PAID (some always-free allowances exist, but the overall exposure is real and partly unbounded).**
Writing the design documents and Terraform code costs **$0**. Provisioning is **not approved** and must not happen.

### 5.1 Terraform

| Component | Verdict | Notes |
|---|---|---|
| Terraform CLI | FREE | Business Source License 1.1 (licensor now IBM). The Additional Use Grant allows production use. The only restriction is offering Terraform in a competitive paid hosted or embedded product, which does not apply here. Changes to MPL-2.0 four years after each release. Verified from the repo LICENSE. |
| Terraform AWS provider | FREE | MPL-2.0 (declared). `terraform init` downloads it free from registry.terraform.io, and `terraform validate`/`fmt` work **without AWS credentials**. |
| `terraform plan` / `apply` | **Blocked** | Both need real AWS credentials. `apply` creates billable resources. Neither may run without user approval. Recommendation: no AWS credentials in the environment, and CI runs only `fmt -check` and `validate` (with `-backend=false`). Do not use HCP Terraform / Terraform Cloud remote state (paid tiers, needs an account). |

### 5.2 Mandatory 7-point escalation: provisioning the AWS reference architecture

**1. Service:** Amazon Web Services. S3, Lambda, SageMaker AI (training + real-time or serverless endpoint), Bedrock (LLM + embeddings), OpenSearch Serverless (vector search), Step Functions, API Gateway, Cognito, ECS Fargate, DynamoDB, CloudWatch, KMS, Secrets Manager. Hidden extras that usually come with them: NAT Gateway/VPC endpoints, data egress, CloudWatch log ingestion, ECR storage.

**2. Purpose:** Cloud deployment of the platform. The local→AWS mapping is: SQLite→DynamoDB/S3, LightGBM scoring→SageMaker endpoint, Ollama→Bedrock, Chroma→OpenSearch Serverless, LangGraph→Step Functions/Lambda, FastAPI+Streamlit→API Gateway/Lambda/Fargate, API key→Cognito, `.env`→Secrets Manager/KMS.

**3. One-time cost:** $0 to create an account. AWS says "a payment method isn't required to sign up for most new customers" on the Free plan, but it may ask for one for verification. No setup fees.

**4. Recurring cost (indicative, us-east-1, always-on minimal setup, checked 2026-11-26):**

| Service | Indicative rate | Minimal monthly (24×7) | Source |
|---|---|---|---|
| OpenSearch Serverless, classic vector collection | ~$0.24/OCU-hr. **Minimum of 2 OCUs** (1 OCU in dev-test mode without standby). Vector collections need their own OCU set. Storage ~$0.02/GB-mo. | **~$175 (dev-test) to ~$350 (HA)** | aws.amazon.com/opensearch-service/pricing/ (rate taken from page examples) |
| OpenSearch Serverless, NextGen collection | Scales to 0 OCU after 10 min idle. Hot storage ~$0.30/GB-mo. | ~$0 idle, billed per OCU-hr when active | same |
| SageMaker AI real-time endpoint | Hourly per instance, e.g. ml.c5.xlarge ~$0.204/hr (page example). Free tier: 125 h/mo m4/m5.xlarge for the first 2 months only. | **~$149** per always-on instance | aws.amazon.com/sagemaker/ai/pricing/ |
| SageMaker serverless inference | ~$0.00004/s at 2 GB. Free tier: 150k s/mo for the first 2 months. | Low at demo volume | same |
| ECS Fargate (0.5 vCPU / 1 GB, x86) | $0.04048/vCPU-hr, $0.00445/GB-hr | **~$18 per task** | aws.amazon.com/fargate/pricing/ |
| Secrets Manager | $0.40/secret/mo + $0.05/10k calls | ~$1–2 | aws.amazon.com/secrets-manager/pricing/ |
| KMS customer-managed key | $1/key/mo. 20k requests/mo free, then $0.03/10k. | ~$1–3 | aws.amazon.com/kms/pricing/ |
| NAT Gateway (if Fargate/Lambda run in private subnets) | Hourly + per-GB (**not verified this session**) | likely ~$30+ | COST_UNCERTAIN |
| **Indicative floor** | | **~$200 (dev-test, no NAT) to ~$550+ (HA)** per month | |

**5. Usage-based costs and maximum exposure:**
- Lambda: 1M requests + 400k GB-s per month free, then $0.20/M requests + $0.0000166667/GB-s.
- Step Functions Standard: 4,000 transitions per month free (always), then $0.025 per 1k.
- API Gateway: REST $3.50/M, HTTP $1.00/M. 1M calls per month are free for 12 months for new customers only.
- Bedrock: per-token on-demand pricing, which varies by model (e.g. small models ~$0.04–$0.10 per 1M input tokens). There is no Bedrock-specific free tier. Larger models cost far more.
- Data egress: ~$0.09/GB (from the API Gateway page example). S3, DynamoDB, CloudWatch and Cognito have free allowances, but the exact current limits were **not verified this session**, so they are COST_UNCERTAIN.
- **Maximum exposure: unbounded** on a Paid plan, because nothing caps per-token, per-request or always-on charges. AWS Budgets alert but do not stop spend. A leaked key or a runaway agent loop calling Bedrock could cost hundreds to thousands of dollars. On the new **Free plan** (up to $200 credits, up to 6 months), charges stay at $0, but a single OpenSearch Serverless classic collection would use up the credits in roughly 1–5 weeks. AWS also blocks some services on the Free plan, and it is unverified whether OpenSearch Serverless, SageMaker endpoints and Bedrock are among them.

**6. Free alternatives (already in the MVP):** SQLite (DynamoDB/RDS), local filesystem (S3), LightGBM/XGBoost in-process + FastAPI (SageMaker endpoint), Ollama `llama3.2:3b` + `nomic-embed-text` (Bedrock), ChromaDB local (OpenSearch Serverless), LangGraph + SQLite checkpointer (Step Functions), uvicorn/Streamlit locally (API Gateway/Lambda/Fargate), API key in git-ignored `.env` (Cognito/Secrets Manager), Python logging + audit table (CloudWatch). Optionally LocalStack (community edition) or `docker compose` for local AWS-like emulation, but that adds RAM load on an 8 GB machine and is not required.

**7. Why free alternatives are insufficient:** **They are sufficient for the MVP and all acceptance criteria (AC1–AC14).** AC13 explicitly requires AWS to be design-only. The only thing the free path cannot give is a live, publicly reachable cloud deployment demonstrating real AWS operation. That is a portfolio nice-to-have, not a requirement, and paying for it is the user's decision alone.

**Conclusion: AWS stays design-only (architecture doc + Terraform written, `validate` only, never `plan`/`apply`). Provisioning is pending explicit user approval.** List it as pending in DELIVERY_REPORT.md.

## 6. GitHub and CI

| Component | Verdict | Notes |
|---|---|---|
| GitHub public repo + Actions on standard hosted runners | FREE | Free for public repos and does not count against quota. Larger runners are billed, so do not use them. |
| GitHub private repo on Free plan | FREE_WITH_LIMITS | $12/month included compute (~2,000 Linux minutes), 500 MB artifacts/packages, 10 GB cache per repo. With **no payment method on file**, usage is blocked at the limit rather than billed. Use Linux runners only (macOS minutes cost ~10× more). |
| Repo creation, `git push`, visibility change, releases | **Approval-gated** | External publication. Not done in this unattended run. List as pending in DELIVERY_REPORT.md. |

Source: docs.github.com/en/billing/concepts/product-billing/github-actions

## 7. Recommended protections

1. No AWS credentials in the environment, `.env`, CI secrets or Terraform files. CI runs `terraform fmt -check` + `terraform validate` only, with `-backend=false`.
2. If the user ever approves AWS: use the **Free plan** (no payment method, credit-capped, no overage) first. Set up AWS Budgets with alerts at $1/$5/$10, Cost Anomaly Detection, and an SCP or IAM deny on `aoss:CreateCollection`, `sagemaker:CreateEndpoint` and `bedrock:InvokeModel*` until each is explicitly approved. Prefer OpenSearch NextGen (scale-to-zero) or S3 Vectors over classic collections, SageMaker serverless inference over real-time endpoints, and Lambda over Fargate. Avoid NAT Gateways. Use narrowly scoped IAM keys. Run `terraform destroy` immediately after any demo.
3. Disable telemetry and SaaS hooks: `ANONYMIZED_TELEMETRY=False` (Chroma), Streamlit `gatherUsageStats=false`, no LangSmith/LangGraph Platform keys, no Ollama cloud models or sign-in.
4. GitHub: no payment method on the account, public repo (free Actions), standard Linux runners only, `timeout-minutes` on jobs.
5. Pull at most `llama3.2:3b` + `nomic-embed-text`. Do not pull `qwen2.5:3b`, since its licence is restricted.
6. Use no Kaggle account or API token. Use self-generated synthetic data.

## 8. Evidence (checked 2026-11-26)

- https://huggingface.co/Qwen/Qwen2.5-3B-Instruct/blob/main/LICENSE
- https://ollama.com/library/qwen2.5:3b
- https://ollama.com/library/llama3.2:3b
- https://dev.meta.ai/llama/llama3_2/license (redirect target of llama.com/llama3_2/license)
- https://ollama.com/library/nomic-embed-text and https://huggingface.co/nomic-ai/nomic-embed-text-v1.5
- https://raw.githubusercontent.com/hashicorp/terraform/main/LICENSE
- https://aws.amazon.com/free/ and https://aws.amazon.com/free/free-tier-faqs/
- https://aws.amazon.com/opensearch-service/pricing/
- https://aws.amazon.com/sagemaker/ai/pricing/
- https://aws.amazon.com/bedrock/pricing/
- https://aws.amazon.com/fargate/pricing/
- https://aws.amazon.com/lambda/pricing/
- https://aws.amazon.com/step-functions/pricing/
- https://aws.amazon.com/api-gateway/pricing/
- https://aws.amazon.com/kms/pricing/
- https://aws.amazon.com/secrets-manager/pricing/
- https://docs.github.com/en/billing/concepts/product-billing/github-actions
- https://github.com/amazon-science/fraud-dataset-benchmark (secondary source for the Kaggle credit card fraud licence)

AWS rate tables did not render in the fetched pages. Rates were taken from AWS's own worked examples on those pages and are **indicative**. Confirm with the AWS Pricing Calculator before any approval decision.
