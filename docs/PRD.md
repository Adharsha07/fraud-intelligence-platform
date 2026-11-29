# PRD — Agentic AI Fraud Detection & Risk Intelligence Platform

Owner: project-director · Status: approved (user decision 2026-11-26, unattended run)

## 1. Problem
Financial institutions process high transaction volumes. Rule-based fraud systems generate excessive false positives; investigators manually review histories; policy/compliance documents are scattered; ML models flag transactions without context; reports are written by hand; new fraud patterns need continuous evaluation and retraining.

## 2. Target users
Fraud investigators, risk analysts, compliance officers, financial operations teams.

## 3. Scope (MVP, local-first)
1. Synthetic transaction generator + ingestion + schema validation into a local store.
2. ML fraud scoring (gradient-boosted trees) with SHAP explanations, evaluation metrics and a retraining script.
3. RAG over **synthetic** fraud-policy and compliance documents with local embeddings and a local vector store.
4. Agentic investigation workflow (LangGraph): pull transaction history → score/explain → retrieve policy evidence → LLM risk narrative → recommend action → **pause for human approval** → finalise.
5. Investigation report generation (Markdown) on approval.
6. FastAPI backend + Streamlit investigator dashboard.
7. AWS deployment **design only**: architecture doc, local→AWS mapping, Terraform written but never applied.

### Non-goals
Real customer/financial data; real AWS provisioning; production auth/SSO; real-time streaming at scale; paid LLM APIs; multi-tenant.

## 4. Functional requirements
- FR1 Generate N synthetic transactions (customers, merchants, devices, geo, amounts, timestamps) with injected fraud patterns (card testing, account takeover, geo-velocity, high-risk merchant, amount spikes); reproducible via seed.
- FR2 Ingestion validates each record (pydantic); invalid records are rejected and counted, valid ones persisted to SQLite.
- FR3 Train fraud model; persist model + metrics (ROC-AUC, PR-AUC, precision/recall/F1 at threshold, confusion matrix) as JSON; retraining script versions models.
- FR4 Score a transaction: probability, risk band, top SHAP feature contributions.
- FR5 Ingest policy docs → chunk → embed (Ollama `nomic-embed-text`) → local vector store; query returns top-k chunks with source + citations.
- FR6 Investigation workflow per transaction with checkpointed state; status `awaiting_approval` until a human approves/rejects/overrides the recommended action.
- FR7 LLM narrative via Ollama small model; deterministic fallback if Ollama unavailable (app must still work).
- FR8 Markdown investigation report including transaction facts, score, SHAP drivers, history summary, cited policy evidence, recommendation, human decision, timestamps.
- FR9 REST API for all of the above; API-key protected mutating endpoints; health endpoint.
- FR10 Streamlit UI: transaction queue (flagged), detail with SHAP chart, start investigation, review/approve, view/download report, model metrics page, policy search.
- FR11 Audit log of investigation decisions.

## 5. Acceptance criteria (testable)
- AC1 `generate` produces the requested number of rows with fraud rate within configured ±2 pp; same seed → identical output.
- AC2 Ingestion rejects malformed records (e.g. negative amount, bad currency, missing id) and reports counts; valid records are queryable.
- AC3 Training produces a model file and metrics JSON; test-set ROC-AUC ≥ 0.85 on synthetic data.
- AC4 Scoring endpoint returns probability ∈ [0,1], risk band, and ≥3 SHAP contributions.
- AC5 Retraining script creates a new model version and records metrics; prior version retained.
- AC6 Policy RAG returns relevant chunks with source document names for a fraud query (e.g. "account takeover" retrieves the ATO policy).
- AC7 Starting an investigation runs to `awaiting_approval` with a recommendation + evidence; nothing is finalised without a human decision.
- AC8 Approving/rejecting resumes the workflow and produces a report containing decision, evidence citations and SHAP drivers; decision logged in audit log.
- AC9 Workflow works end-to-end with Ollama stopped (deterministic fallback), and uses the LLM when available.
- AC10 Mutating API endpoints reject requests without a valid API key (401/403); inputs validated (422).
- AC11 Streamlit UI starts and talks to the API (queue, detail, investigate, approve, report, metrics, policy search).
- AC12 One-command local setup and run scripts; automated test suite passes without Ollama or network.
- AC13 AWS design doc + Terraform present, `never applied`; no AWS resources created.
- AC14 No secrets in repo; `.env.example` present; security audit performed.

## 6. Constraints
MacBook Air M2 8 GB RAM; ≤1 local LLM loaded (≤3B quantized); $0 extra cost; synthetic data only; Python 3.11 venv.

## 7. Assumptions
Single local user/analyst team; API key auth sufficient for local demo; synthetic data is representative enough for a portfolio demo; Ollama models `llama3.2:3b` (ADR-013; originally `qwen2.5:3b`) and `nomic-embed-text` may be pulled (free, open weights).
