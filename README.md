# Fraud Intelligence Platform

**Agentic AI fraud detection and investigation, running entirely on a laptop.**

The platform scores payment transactions with a gradient-boosted model and SHAP explanations. A LangGraph agent then investigates each flagged transaction: it pulls the customer's history, retrieves the relevant fraud and compliance policy passages (RAG), writes a risk narrative and recommends an action. The workflow then **pauses for a human analyst to approve, reject or override**, and only after that decision does it write an audit-logged Markdown investigation report. It runs locally at $0 on a MacBook Air M2 with 8 GB RAM. The only external models are an optional local Ollama LLM and embedder, and if Ollama is not running the app falls back to deterministic templates. All data is synthetic. An AWS deployment is designed and written as Terraform but has **never been applied**.

> Built with Llama (optional local narrative model `llama3.2:3b`, see [Licences](#licence-and-notices)).

---

## Features

- **Synthetic data with ingestion and validation.** A seeded generator produces transactions with five fraud patterns (card testing, account takeover, geo-velocity, high-risk merchant, amount spike), including subtle fraud, hard legitimate cases and label noise. Ingestion validates every record with pydantic, then rejects and counts the bad ones.
- **ML fraud scoring with explanations.** A time-based split, leakage-safe features computed only from prior history, a sklearn `GradientBoostingClassifier` (XGBoost is used if it is installed with libomp), SHAP top contributions per transaction, metrics JSON, and a versioned registry with `if_better` promotion on retrain.
- **Policy RAG.** Ten self-authored synthetic policy documents are chunked by heading, embedded with Ollama `nomic-embed-text` (or a deterministic hashing embedder) and stored in SQLite. Search uses NumPy cosine similarity, with BM25 as the lexical fallback.
- **Agentic investigation (LangGraph).** The graph is `load_context` → `score_and_explain` → `retrieve_evidence` → `assess_risk` (LLM or template narrative) → `recommend` (deterministic rules) → `human_review` **interrupt** → `finalize`. Checkpoints are stored in SQLite, so an investigation waiting for approval survives an API restart.
- **Human in the loop.** Nothing is final without an analyst decision. The LLM writes only the narrative and never chooses the action.
- **Reports and audit.** Markdown reports contain the decision, transaction facts, SHAP drivers, history, recommendation, narrative and cited policy chunks. An append-only `audit_log` records every investigation event.
- **FastAPI and Streamlit.** The REST API is protected by an API key and has OpenAPI docs at `/docs`. The investigator UI has pages for the flagged queue, transaction detail, investigations and approval, model metrics, and policy search.

## Architecture

```mermaid
flowchart LR
    subgraph Offline["Offline pipeline (python -m fraudintel.cli)"]
        GEN[generate<br/>synthetic CSV] --> ING[ingest<br/>pydantic validation]
        TRN[train / retrain<br/>features + GBM + SHAP] --> REG[(artifacts/models/vN<br/>model + metrics.json)]
        SCO[score-all<br/>fills flagged queue]
        IDX[index-policies<br/>chunk + embed]
    end

    POL[/data/policies/*.md<br/>synthetic policy docs/] --> IDX
    ING --> DB[(SQLite data/app.db<br/>transactions, scores,<br/>investigations, audit_log,<br/>policy_chunks)]
    DB --> TRN
    REG --> SCO --> DB
    IDX --> DB

    subgraph API["FastAPI (uvicorn, 127.0.0.1:8000, X-API-Key)"]
        R[REST routes] --> SC[FraudScorer<br/>probability + SHAP]
        R --> AG
        subgraph AG["LangGraph investigation agent"]
            direction TB
            A1[load_context] --> A2[score_and_explain] --> A3[retrieve_evidence<br/>policy RAG] --> A4[assess_risk<br/>narrative] --> A5[recommend<br/>deterministic rules] --> A6{{human_review<br/>interrupt}} --> A7[finalize<br/>report + audit]
        end
    end

    SC --> REG
    AG --> CK[(SQLite data/checkpoints.db<br/>LangGraph checkpoints)]
    AG --> DB
    A7 --> RPT[(reports/generated/*.md)]
    A4 -. optional .-> OLL[Ollama localhost:11434<br/>llama3.2:3b]
    A4 -. fallback .-> TPL[Deterministic<br/>template narrative]
    A3 -. optional .-> EMB[Ollama nomic-embed-text<br/>else hashing embedder / BM25]

    UI[Streamlit UI<br/>127.0.0.1:8501] -- HTTP + X-API-Key --> R
    Analyst((Investigator)) --> UI
    Analyst -- approve / reject / override --> UI
```

For the full design (interface contracts, schema, agent state, fallbacks and security boundaries) see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Decisions are in [docs/DECISIONS.md](docs/DECISIONS.md) (ADR-001 to ADR-017).

### Architecture diagram

The same system drawn top to bottom, with the module that owns each part, so every box can be found in the code.

```mermaid
flowchart TB
    subgraph Inputs["Inputs"]
        direction LR
        GEN["Synthetic generator<br/>data/generator.py, seeded"]
        POL[("data/policies<br/>10 synthetic policy .md files")]
    end

    subgraph Offline["Offline pipeline, python -m fraudintel.cli"]
        ING["ingest<br/>data/ingest.py, pydantic checks"]
        TRN["train or retrain<br/>ml/train.py, GBM, SHAP, if_better promotion"]
        SCO["score-all<br/>ml/scoring.py, fills the flagged queue"]
        IDX["index-policies<br/>rag/indexer.py, chunk and embed"]
    end

    subgraph Store["Storage"]
        DB[("data/app.db SQLite<br/>transactions, scores, investigations,<br/>audit_log, policy_chunks")]
        REG[("artifacts/models/vN<br/>model and metrics.json")]
        CK[("data/checkpoints.db<br/>LangGraph checkpoints")]
        RPT[("reports/generated<br/>Markdown reports")]
    end

    subgraph Front["Interfaces"]
        AN(["Investigator"])
        UI["Streamlit UI, ui/app.py and ui/pages<br/>queue, detail, investigations, metrics, policy search"]
        API["FastAPI, api/main.py and api/routes<br/>127.0.0.1:8000, X-API-Key"]
    end

    subgraph Agent["Investigation agent, src/fraudintel/agent"]
        SVC["InvestigationService<br/>service.py, per-investigation lock"]
        GRAPH["LangGraph workflow<br/>graph.py and nodes.py"]
        SCORER["FraudScorer<br/>ml/scoring.py, probability and SHAP"]
        RET["PolicyRetriever<br/>rag/retriever.py, vector else BM25"]
        NARR["assess_risk narrative<br/>llm/factory.py, prompts.py"]
        RULES["Deterministic action<br/>rules.py"]
    end

    subgraph Ext["Local model services, optional"]
        direction LR
        OLL["Ollama localhost:11434<br/>llama3.2:3b, nomic-embed-text"]
        TPL["TemplateLLM and HashingEmbedder<br/>llm/fallback.py"]
    end

    GEN -- "transactions.csv" --> ING
    ING --> DB
    DB --> TRN
    TRN --> REG
    REG --> SCO
    SCO -- "scores" --> DB
    POL --> IDX
    IDX -- "policy_chunks" --> DB

    AN --> UI
    UI -- "HTTP with X-API-Key" --> API
    API --> SVC
    SVC --> GRAPH
    SVC -- "investigations, audit_log" --> DB
    GRAPH --> SCORER
    GRAPH --> RET
    GRAPH --> NARR
    GRAPH --> RULES
    GRAPH -- "pause and resume" --> CK
    GRAPH -- "finalize" --> RPT
    REG -- "current model" --> SCORER
    DB -- "policy_chunks" --> RET
    NARR -. "if reachable" .-> OLL
    RET -. "query embeddings, if reachable" .-> OLL
    NARR -. "fallback" .-> TPL
```

The offline pipeline runs first: it validates and loads the synthetic transactions, trains a model into the versioned registry, scores every transaction and indexes the policy documents, all into `data/app.db`. The analyst then works only through the Streamlit UI, which calls the FastAPI app over HTTP. The API hands each investigation to `InvestigationService`, which drives the LangGraph workflow and keeps its state in `data/checkpoints.db` so a paused investigation survives a restart. Ollama is optional: without it the narrative comes from a template and policy search uses BM25 or the hashing embedder, and the action always comes from `rules.py`, never from the model text.

### Step-by-step flow

What happens to one investigation, from the analyst's click to the finished report.

```mermaid
flowchart TD
    S(["Start: analyst clicks Start investigation"]) --> Q{"Transaction exists, fewer than 8 jobs queued, none already active?"}
    Q -- "no" --> REF(["Refused: 404, 503 or 409, nothing created"])
    Q -- "yes" --> C["Create investigation as running, API answers 202"]
    C --> L["load_context: transaction and prior customer history"]
    L --> LF{"Transaction loaded?"}
    LF -- "no" --> F(["Status failed"])
    LF -- "yes" --> SC["score_and_explain: probability, risk band, SHAP drivers, pattern hints"]
    SC --> R["retrieve_evidence: policy search per pattern and for the action"]
    R --> N{"Ollama reachable and narrative valid within the retries?"}
    N -- "yes" --> NL["Narrative from the LLM"]
    N -- "no" --> NT["Narrative from the template"]
    NL --> RC["recommend: rule matrix picks the action from risk band, patterns and amount"]
    NT --> RC
    RC --> H["human_review interrupt: checkpoint saved, status awaiting_approval"]
    H --> AD["Analyst approves, rejects or overrides"]
    AD --> FIN["finalize: final action, Markdown report, audit rows"]
    FIN --> OK{"Finalize succeeded?"}
    OK -- "yes" --> DONE(["Status completed, report ready to download"])
    OK -- "no" --> KEEP["Decision kept, still awaiting_approval, API answers 503"]
    KEEP -- "same decision resubmitted" --> FIN
```

A new investigation is refused before anything is stored when the transaction is unknown (404), when 8 jobs are already queued or running (503), or when the transaction already has an active investigation (409). The narrative step tries the local LLM first and falls back to the deterministic template if Ollama is down or its output fails validation after the retries. The action comes from the rule matrix: low risk clears or monitors, medium asks for step-up authentication, and high risk blocks and contacts the customer or escalates to compliance for large amounts or account takeover and high-risk merchant patterns. On the decision, approve keeps the recommended action, reject sets it to clear and override uses the analyst's choice; if finalising fails, the decision is kept and resubmitting the same decision retries it.

## Tech stack

| Component | Choice | Why |
|---|---|---|
| Language | Python 3.11 (3.11–3.12 supported) | One package (`fraudintel`) shared by the CLI and the API |
| API | FastAPI + uvicorn | Typed request validation, OpenAPI docs, background tasks for long LLM runs |
| UI | Streamlit | Fast analyst dashboard. It talks to the API only over HTTP |
| Storage | stdlib `sqlite3` (WAL), hand-written SQL | No server or container. Fine for a handful of tables on 8 GB RAM |
| ML | scikit-learn `GradientBoostingClassifier` (XGBoost optional) | Works without libomp. Tree models give exact SHAP values |
| Explanations | SHAP `TreeExplainer` | Per-transaction feature contributions |
| Agent | LangGraph + `langgraph-checkpoint-sqlite` | Durable `interrupt()` for human approval, resumable after a restart |
| LLM / embeddings | Ollama `llama3.2:3b`, `nomic-embed-text` (optional) | Free local models, no paid APIs. The licence allows commercial use (ADR-013) |
| Fallbacks | Template narrative, hashing embedder, BM25 | The app and the test suite work with no Ollama and no network |
| Vector store | SQLite table + NumPy cosine | Fewer than 100 chunks, deterministic, no extra service |
| Quality | pytest, pytest-cov, ruff | Offline test suite and linting |
| Cloud (design only) | Terraform for AWS (never applied) | Shows the production path without spending anything |

## Quick start

Prerequisites: macOS or Linux, Python 3.11 or 3.12, `make`. Ollama is optional.

```bash
# 1. One-time setup: creates .venv, installs pinned deps, editable install,
#    and writes .env (mode 600) with a random FRAUDINTEL_API_KEY (the key is never printed)
make setup

# 2. Offline pipeline: generate -> ingest -> train -> score-all -> index-policies
make demo
#    or step by step:
make generate      # N=20000 FRAUD_RATE=0.03 SEED=42 CSV=data/raw/transactions.csv (overridable)
make ingest
make train
make score
make index

# 3. Serve (two terminals)
make api           # FastAPI on http://127.0.0.1:8000  (Swagger UI: http://127.0.0.1:8000/docs)
make ui            # Streamlit on http://127.0.0.1:8501
```

Stop either server with Ctrl-C. The Make targets call `.venv/bin/python -m fraudintel.cli <command>` (`generate`, `ingest`, `train`, `retrain`, `score-all`, `index-policies`). Run `make help` for every target, or `.venv/bin/python -m fraudintel.cli --help` for the CLI.

### Optional: local LLM with Ollama

The app works without Ollama. With it, narratives come from a real model and policy search uses semantic embeddings.

```bash
ollama pull llama3.2:3b         # chat model, about 2 GB
ollama pull nomic-embed-text    # embeddings, about 0.3 GB
# with Ollama running, (re)build the index with real embeddings:
.venv/bin/python -m fraudintel.cli index-policies --rebuild
# when finished, free RAM:
ollama stop llama3.2:3b
```

Only use local model tags. The settings reject `*-cloud` tags.

### Investigate a transaction

Investigations, decisions and reports are available **through the API or the UI only**. There is no CLI command for them. In the UI, open a flagged transaction, click **Start investigation**, wait for `awaiting_approval`, then approve, reject or override on the Investigations page and download the report. For the full API flow (start, poll, decide, report) with `curl`, see [docs/USAGE.md](docs/USAGE.md).

## Configuration

Settings come from `FRAUDINTEL_*` environment variables and the git-ignored `.env` file. Environment variables take precedence. `make setup` copies [`.env.example`](.env.example) to `.env` and replaces the placeholder API key with a random one. Never commit `.env`.

| Variable | Default | Purpose |
|---|---|---|
| `FRAUDINTEL_API_KEY` | `change-me` in the example, random after setup | Required. The API refuses to start if the key is empty or a placeholder. Send it as `X-API-Key` |
| `FRAUDINTEL_API_HOST` / `FRAUDINTEL_API_PORT` | `127.0.0.1` / `8000` | API bind address. `scripts/run_api.sh` always binds to 127.0.0.1 and reads the port from the shell environment |
| `FRAUDINTEL_API_BASE_URL` | `http://127.0.0.1:8000/api/v1` | Where the UI reaches the API |
| `FRAUDINTEL_DATA_DIR`, `_DB_PATH`, `_CHECKPOINT_DB_PATH` | `data`, `data/app.db`, `data/checkpoints.db` | SQLite files |
| `FRAUDINTEL_MODELS_DIR`, `_REPORTS_DIR`, `_POLICIES_DIR` | `artifacts/models`, `reports/generated`, `data/policies` | Model registry, reports, policy corpus |
| `FRAUDINTEL_SEED`, `_GEN_N_TRANSACTIONS`, `_GEN_FRAUD_RATE` | `42`, `20000`, `0.03` | Generator defaults |
| `FRAUDINTEL_MODEL_BACKEND` | `auto` | `auto` (XGBoost if importable, else sklearn), `sklearn`, `xgboost` |
| `FRAUDINTEL_RISK_MEDIUM_THRESHOLD` / `_HIGH_THRESHOLD` | `0.30` / `0.70` | Risk bands. Medium and above is flagged |
| `FRAUDINTEL_SHAP_TOP_K` | `5` | SHAP contributions per score (3–30) |
| `FRAUDINTEL_PROMOTE_TOLERANCE` | `0.01` | `retrain` promotion tolerance |
| `FRAUDINTEL_SAR_AMOUNT_THRESHOLD` | `10000` | Amount that escalates HIGH-risk cases to compliance |
| `FRAUDINTEL_LLM_PROVIDER` | `auto` | `auto` (Ollama if reachable, else template), `ollama`, `template` |
| `FRAUDINTEL_EMBEDDING_PROVIDER` | `auto` | `auto`, `ollama`, `hashing` |
| `FRAUDINTEL_OLLAMA_BASE_URL` | `http://localhost:11434` | Must be localhost unless `FRAUDINTEL_ALLOW_REMOTE_OLLAMA=true` |
| `FRAUDINTEL_OLLAMA_CHAT_MODEL` / `_EMBED_MODEL` | `llama3.2:3b` / `nomic-embed-text` | Local models (cloud tags rejected) |
| `FRAUDINTEL_OLLAMA_TIMEOUT_S` / `_KEEP_ALIVE` | `60` / `5m` | Read timeout and chat model keep-alive |
| `FRAUDINTEL_RAG_TOP_K`, `_CHUNK_SIZE`, `_CHUNK_OVERLAP` | `4`, `900`, `120` | Retrieval and chunking (characters) |
| `FRAUDINTEL_LOG_LEVEL` / `_LOG_FORMAT` | `INFO` / `text` | `text` or `json` logs. The API key is redacted |

`src/fraudintel/config.py` defines more advanced settings (for example `FRAUDINTEL_INGEST_MAX_RECORDS=5000` and `FRAUDINTEL_LLM_PROBE_TTL_S=30`). Telemetry stays off: Streamlit usage stats are disabled in `.streamlit/config.toml`, and LangSmith is never configured.

## Testing

```bash
make test       # offline suite (excludes tests marked "ollama"); no network needed
make cov        # offline suite with coverage
make lint       # ruff check + ruff format --check
make test-all   # includes live-Ollama tests (Ollama must be running)
```

Results from [docs/TEST_REPORT.md](docs/TEST_REPORT.md) (QA run of 2026-11-29, MacBook Air M2):

| Check | Result |
|---|---|
| Full suite | **665 passed, 1 skipped** (the skip is the opt-in live Ollama smoke) |
| End-to-end tests (`tests/e2e`) | **60 passed**: real SQLite, sklearn model, CLI and FastAPI, including a prompt-injection test |
| Live Ollama smoke (`RUN_OLLAMA_SMOKE=1`, `llama3.2:3b`) | **2 passed**. The narrative came from the LLM (`narrative_source == "llm"`) and the fallback path also passed |
| Ruff lint / format | Clean |
| Acceptance criteria | **14 / 14 PASS**. AC11 (live browser session) and AC13 (Terraform validation) are partial |

**Model quality.** On the default synthetic dataset (time-based train/test split), the model clears the acceptance threshold set in the [PRD](docs/PRD.md) (AC3). It catches most fraud, misses some of the deliberately subtle cases and raises a few false alarms on hard legitimate transactions, which is what the generator's realism settings are designed to produce. `make train` prints the metrics for your own run, and the dashboard's **Model Metrics** page shows them in full. All data is synthetic, so these results **say nothing about performance on real fraud**.

## Security

From [docs/SECURITY_REPORT.md](docs/SECURITY_REPORT.md) (verdict **PASS**: 0 Critical, 0 High, 0 Medium, 6 Low, 5 Info):

- Every endpoint except `GET /api/v1/health` requires `X-API-Key`. A missing key returns 401 and a wrong key returns 403, with a constant-time comparison. The key is redacted from logs and never shown in the UI.
- API, UI and Ollama bind to `127.0.0.1`. There is no CORS. The Ollama URL is restricted to localhost.
- Input validation uses strict pydantic models and ID regexes, with a 10 MiB body cap and at most 5,000 records per ingest request. All SQL is parameterised.
- Prompt-injection impact is bounded. The recommended action comes from a deterministic rule engine. Retrieved policy text is fenced and sanitised. LLM output is schema-validated and its citations are filtered. A human approves every outcome.
- No secrets are in the repo: `.env` is git-ignored and `.env.example` contains only placeholders.
- Open Low findings include: model files are loaded with `joblib` without an integrity check (local tampering only), the UI does not validate `FRAUDINTEL_API_BASE_URL`, and the regex-based injection sanitiser could miss unusual encodings. A dependency CVE scan (`pip-audit` 2.10.1, run in an isolated venv against `requirements.txt` and `requirements.lock`) found **no known vulnerabilities** (see the addendum in `docs/SECURITY_REPORT.md`). The unbounded-investigation finding (L-02) was fixed after the audit.

## AWS deployment (design only)

[docs/AWS_DESIGN.md](docs/AWS_DESIGN.md) maps every local component to AWS: S3, Lambda and Step Functions for ingestion; Aurora PostgreSQL with pgvector and `PostgresSaver`; SageMaker for training and the model registry; Bedrock; ECS Fargate for the API and UI; Cognito and API Gateway in place of the API key. Terraform is in `infra/aws/`.

- **Nothing is provisioned.** The Terraform has **never been planned, applied or validated** (the Terraform CLI is not installed on the build machine). `make tf-fmt` only runs `terraform fmt -check` if Terraform is present.
- Deploying it **would cost money**. [docs/COST_REPORT.md](docs/COST_REPORT.md) gives an indicative floor of roughly $200–$550+ per month while running, plus usage charges. Deployment needs explicit approval and a cost review first.

## Known limitations

- **Synthetic data only.** The generator is designed to be realistic (subtle fraud, hard legitimate cases, label noise), but the metrics do not transfer to real fraud.
- **Single API process.** Run uvicorn with **one worker**. Decisions on an investigation are serialised by an in-process lock. A partial unique index blocks duplicate active investigations across processes, but concurrent decisions are not coordinated across workers.
- **Bounded investigation concurrency.** At most **2** investigations run at once and up to **8** can be queued or running. Beyond that, `POST /investigations` returns **503 `too_many_investigations`**. These limits are code constants (`api/deps.py`), not `.env` settings.
- **The LLM is advisory.** The narrative may be incomplete or wrong, especially from a small 3B local model. The action comes from deterministic rules, and a human must approve it.
- **XGBoost is not active by default.** libomp was not installed on the build machine, so `auto` resolves to the sklearn backend.
- **No CLI for investigate, approve or report.** Use the API or the UI.
- **Demo-grade auth.** There is one shared API key, and the analyst name is supplied in the request body. There is no SSO or RBAC.
- The live Streamlit UI was covered by automated AppTest and client tests only. Retrieval with `nomic-embed-text` was not exercised in the live API run (see TEST_REPORT §10).

## Project structure

```
.
├── Makefile                  # all local commands (make help)
├── scripts/                  # setup.sh, demo.sh, run_api.sh, run_ui.sh
├── src/fraudintel/
│   ├── cli.py                # generate | ingest | train | retrain | score-all | index-policies
│   ├── config.py             # typed FRAUDINTEL_* settings
│   ├── data/                 # synthetic generator, reference tables, ingestion
│   ├── domain/               # pydantic models: transaction, scoring, investigation
│   ├── ml/                   # features, backends, training, registry, scoring + SHAP
│   ├── rag/                  # chunking, indexer, vector store, BM25, retriever
│   ├── llm/                  # Ollama client, template LLM, hashing embedder, factory
│   ├── agent/                # LangGraph graph, nodes, rules, prompts, service
│   ├── reports/              # Markdown report rendering
│   ├── storage/              # SQLite schema and repositories
│   └── api/                  # FastAPI app, routes, schemas, errors, deps
├── ui/                       # Streamlit app (queue) + pages/ (detail, investigations, metrics, policy search)
├── data/policies/            # 10 synthetic policy documents (tracked)
├── tests/                    # unit, API, UI, e2e tests + fixtures
├── infra/aws/                # Terraform modules/environments (design only, never applied)
└── docs/                     # architecture, decisions, usage, API, troubleshooting, reports
```

Generated files (`data/raw/*.csv`, `data/*.db`, `artifacts/models/`, `reports/generated/`) are git-ignored. `make clean` deletes them and keeps the policies and `.env`.

## Documentation

- [docs/USAGE.md](docs/USAGE.md): end-to-end walkthrough (CLI, API, UI)
- [docs/API.md](docs/API.md): REST endpoints, schemas and error codes
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md): common problems and fixes
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/DECISIONS.md](docs/DECISIONS.md), [docs/PRD.md](docs/PRD.md)
- [docs/TEST_REPORT.md](docs/TEST_REPORT.md), [docs/SECURITY_REPORT.md](docs/SECURITY_REPORT.md), [docs/COST_REPORT.md](docs/COST_REPORT.md), [docs/AWS_DESIGN.md](docs/AWS_DESIGN.md)

## Future improvements

- Model-file integrity checks (SHA-256 in the registry) and a URL check for the UI's API base URL (Security L-01, L-03).
- Configurable concurrency limits, and a real job queue if more than one API worker is needed.
- Unicode normalisation before prompt sanitising (L-06), plus a live prompt-injection evaluation.
- Run the dependency CVE scan (`pip-audit`) automatically in CI (so far it has only been run manually).
- Postgres/pgvector storage backends for the AWS path.

## Licence and notices

Released under the [MIT Licence](LICENSE).

Third-party model notice: the optional chat model is pulled by the user with `ollama pull` and is not redistributed here. **Built with Llama.** Llama 3.2 is licensed under the Llama 3.2 Community License, Copyright © Meta Platforms, Inc. All Rights Reserved. Use is subject to the [Llama 3.2 Community License](https://www.llama.com/llama3_2/license/) and the [Acceptable Use Policy](https://www.llama.com/llama3_2/use-policy/). `nomic-embed-text` is Apache-2.0.
