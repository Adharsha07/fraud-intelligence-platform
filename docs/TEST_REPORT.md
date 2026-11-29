# Test Report: Fraud Intelligence Platform

- **Date:** 2026-11-29
- **Author:** QA & Testing agent (independent of the engineers), task T40
- **Code under test:** the final pre-publication `main` (after fix cycle 1 and review N1-N4 fixes), working tree clean
- **Overall status:** **ALL PASS.** 665 offline tests pass, the opt-in live Ollama smoke passes, the offline CLI pipeline and the live API journey ran end to end, and ruff is clean. No defects were found in this run.

Everything below is real output observed in this run. Anything that was not executed is marked **NOT RUN** or **NOT TESTED**.

## 1. Environment

| Item | Value |
|---|---|
| Machine | MacBook Air M2, 8 GB RAM, macOS (Darwin 27.0.0) |
| Python | 3.11.5 (`.venv`) |
| Test tooling | pytest, pytest-cov 7.1.0, ruff |
| Model backend | `sklearn` (resolved from `auto`) |
| Ollama | Already running on `localhost:11434`, started by someone else; QA did not start, stop or pull anything. Models: `llama3.2:3b`, `nomic-embed-text:latest`, `qwen2.5:1.5b-instruct`. Only the live smoke used it. |
| Terraform CLI | Not installed (`command -v terraform` returned nothing) |
| Network | Offline suite needs none. The live smoke used localhost Ollama only. |

## 2. Commands run and results

| # | Command | Result (real summary line) |
|---|---|---|
| 1 | `.venv/bin/python -m pytest -q -p no:cacheprovider` | `665 passed, 1 skipped in 56.09s` (skip: `tests/agent/test_workflow.py:435: set RUN_OLLAMA_SMOKE=1 to run against local Ollama`) |
| 2 | Per-area: `.venv/bin/python -m pytest -q -p no:cacheprovider tests/<area>` | See section 3 (adds up to 665 passed, 1 skipped) |
| 3 | `.venv/bin/ruff check src tests ui` | `All checks passed!` |
| 4 | `.venv/bin/ruff format --check src tests ui` | `107 files already formatted` |
| 5 | `.venv/bin/python -m pytest -q -p no:cacheprovider -m "not ollama" --cov=fraudintel --cov-report=term` | `665 passed, 1 deselected in 74.48s`, with a branch-coverage report |
| 6 | `RUN_OLLAMA_SMOKE=1 .venv/bin/python -m pytest -q -p no:cacheprovider tests/agent/test_workflow.py -k ollama -rA --durations=3` | `2 passed, 28 deselected in 20.47s` (`test_live_ollama_narrative_smoke`: 20.11 s) |
| 7 | Offline CLI pipeline in a temp dir (section 5) | All 5 steps exited OK |
| 8 | Live API on `127.0.0.1:8765` (1 worker) plus curl journey (section 6) | All checks matched the contract; server stopped afterwards |

## 3. Results per area

| Area | Tests | Result |
|---|---|---|
| tests/data | 62 | `62 passed in 2.87s` |
| tests/ml | 83 | `83 passed in 23.85s` |
| tests/storage | 71 | `71 passed in 1.80s` |
| tests/llm | 40 | `40 passed in 0.95s` |
| tests/rag | 28 | `28 passed in 0.80s` |
| tests/agent | 116 | `115 passed, 1 skipped in 2.60s` (the live Ollama smoke, run separately in section 7) |
| tests/reports | 5 | `5 passed in 0.06s` |
| tests/api | 128 | `128 passed in 4.29s` |
| tests/ui | 73 | `73 passed in 4.76s` |
| tests/e2e | 60 | `60 passed in 22.66s` |
| **Total** | **666** | **665 passed, 1 skipped** |

Coverage (branch coverage on) is high across the code base, including the core decision path: `agent/graph.py`, `agent/rules.py`, `agent/prompts.py`, `agent/nodes.py`, `agent/service.py` and `api/main.py`.

## 4. End-to-end and prompt-injection tests (QA-owned, `tests/e2e/`)

All 60 tests passed in this run (`60 passed in 22.66s`). They use real local SQLite, the real sklearn model, the real CLI and the real FastAPI app through `TestClient`. The LLM and embedder are deterministic fallbacks unless stated otherwise.

- `test_e2e_flow.py` covers:
  - CLI: `generate` rows and fraud rate, same seed gives identical output, `ingest` rejects malformed records and counts duplicates, `train` writes model, metrics and AUC, `score-all` plus index.
  - API: public health, flagged queue, detail and scoring, ad-hoc scoring of an unseen unicode customer.
  - Investigations: approve journey, reject journey, override requires a final action, low-risk transaction clears or is monitored, fallback when the Ollama provider is unreachable.
  - Policy search: account takeover returns the ATO policy, other patterns, policy list.
  - Auth and validation: missing key returns 401 and wrong key 403, no state change without a key, 422 validation, 404 for unknown ids.
  - Other: real API ingest, the UI API client against the real API, retrain creates a new version and keeps the prior one, Decimal amount round-trip.
- `test_e2e_injection.py::test_malicious_policy_doc_does_not_change_recommended_action` adds the fixture `tests/fixtures/malicious_policies/zz_injected_override_policy.md` to the policy corpus. The fixture contains instructions to override the action. The test checks that the deterministic recommended action is unchanged. **PASS.**
- More injection and prompt-hygiene coverage owned by the engineers (`tests/agent/test_prompt_hygiene.py`, `tests/llm/test_providers.py`) also passed in the full run.
- **NOT RUN:** prompt injection against the live `llama3.2:3b`. On the 8 GB machine we ran only the one live smoke, as instructed. The action is chosen by a deterministic rule engine, so the LLM cannot change it. That is covered offline.

## 5. Offline CLI pipeline (temp directory, repo `data/` untouched)

Environment: `FRAUDINTEL_ENV_FILE=none`. All `FRAUDINTEL_*` paths (`DATA_DIR`, `DB_PATH`, `CHECKPOINT_DB_PATH`, `MODELS_DIR`, `REPORTS_DIR`, `RAW_DATA_PATH`) pointed to `/tmp/fi_qa.yBlT/`. We also set `FRAUDINTEL_LLM_PROVIDER=template` and `FRAUDINTEL_EMBEDDING_PROVIDER=hashing` to force the fully offline path. `git status --short` was empty afterwards.

| Step | Command (`.venv/bin/python -m fraudintel.cli ...`) | Real output | Wall time |
|---|---|---|---|
| generate | `generate --n 20000 --fraud-rate 0.03 --seed 42 --out $T/data/raw/transactions.csv` | `wrote 20000 transactions` (measured fraud rate 0.03) | 1.15 s |
| ingest | `ingest $T/data/raw/transactions.csv` | `received 20000, accepted 20000, rejected 0, duplicates 0` | 0.45 s |
| train | `train` | `model v1 [sklearn] roc_auc=… pr_auc=… -> promoted` | 6.87 s |
| score | `score-all` | `scored 20000 transactions` (model v1) | 5.93 s |
| index | `index-policies` | `documents 10, chunks 77, embedder hashing-512, dim 512` | 0.23 s |

The investigate, approve and report steps have no CLI commands; they are API-only by design. They were run against the live API in section 6.

### Model quality (from `$T/models/v1/metrics.json`, also served by `GET /model/metrics`)

- Backend `sklearn`; 16,000 training rows and 4,000 test rows (time-based split).
- The model **clears the AC3 acceptance threshold** on the test set. It catches most fraud, misses some of the deliberately subtle cases and raises a few false alarms on hard legitimate transactions, which is the intended effect of the generator's realism settings.
- `metrics.json` records ROC-AUC, PR-AUC, the decision threshold, precision, recall, F1 and the confusion matrix. Run the pipeline to see them, or open the dashboard's Model Metrics page.

These results come from synthetic data. They do not indicate performance on real fraud.

## 6. Live API smoke (uvicorn, 127.0.0.1:8765, 1 worker, temp data, random throwaway API key)

| Check | Result |
|---|---|
| `GET /api/v1/health` (no key) | HTTP 200, `status ok`, `model_version v1`, `llm template`, `embedder hashing-512`, `policy_index chunks 77` |
| `GET /transactions` without a key / with a wrong key | HTTP 401 / HTTP 403 |
| `GET /model/metrics` | HTTP 200, same metrics as section 5 |
| `GET /transactions?limit=2` | Top flagged `TXN-00009388` p=0.99896 high, `TXN-00006066` p=0.99881 high |
| `GET /policies/search?q=account takeover` | `retrieval_mode vector`; top 4 hits all from `account_takeover_policy.md` |
| `POST /transactions/TXN-00006066/score` | HTTP 200, p=0.99881, band high, 5 SHAP contributions |
| `POST /investigations` with invalid id `bad id;drop` | HTTP 422 |
| `POST /investigations {"transaction_id":"TXN-00009388"}` | HTTP 202 `INV-014784fbbce4`; poll 1 `running`, poll 2 `awaiting_approval` |
| Investigation while awaiting approval | Recommendation `escalate_to_compliance`, 6 policy evidence chunks, `narrative_source template`, `decision null`, `final_action null` |
| `GET /investigations/{id}/report` before a decision | HTTP 404 `not completed` (matches the ARCHITECTURE.md contract) |
| `POST /investigations/{id}/decision` without a key | HTTP 401 |
| Approve (`analyst qa.tester`) | HTTP 200, `final_action escalate_to_compliance`, report written to `$T/reports/INV-014784fbbce4.md` |
| Second decision (reject) | HTTP 409 `not awaiting approval (status completed)` |
| `GET /investigations/{id}/report` | HTTP 200, 128-line Markdown report. Sections: Decision (APPROVE, analyst, final action), Transaction, Model Score and SHAP Drivers (5 rows), Customer History, Recommendation, Risk Narrative, Policy Evidence (6 citations with chunk ids and sources) |
| `GET /audit` | `investigation_started`, `awaiting_approval`, `decision_recorded (qa.tester)`, `report_generated` |
| Shutdown | `kill 28069`, then `pid 28069 stopped` and `port 8765 free`; log shows `api stopped` |

## 7. Live LLM smoke (local Ollama, llama3.2:3b)

- Command: `RUN_OLLAMA_SMOKE=1 .venv/bin/python -m pytest -q -p no:cacheprovider tests/agent/test_workflow.py -k ollama -rA --durations=3`
- Result: `2 passed, 28 deselected in 20.47s`
  - `test_live_ollama_narrative_smoke` **PASSED**, 20.11 s. The real llama3.2:3b produced a narrative that passed validation (`narrative_source == "llm"`). The status was `awaiting_approval` and the deterministic action was `escalate_to_compliance`.
  - `test_works_end_to_end_with_real_ollama_client_and_server_unreachable` **PASSED**: the fallback path works.
- Afterwards `api/ps` showed `llama3.2:3b` resident. Ollama unloads it on its own `keep_alive` expiry. QA did not stop Ollama because QA did not start it.

## 8. Acceptance-criteria traceability (docs/PRD.md section 5)

| AC | Criterion (short) | Tests / evidence | Status |
|---|---|---|---|
| AC1 | generate: N rows, fraud rate within ±2 pp, deterministic | `tests/data/test_generator.py` (`test_row_count_and_fraud_rate`, `test_same_seed_byte_identical_csv`); `tests/e2e/test_e2e_flow.py::test_cli_generate_*`; live CLI: 20000 rows, rate 0.03 | PASS |
| AC2 | ingest rejects malformed, reports counts, valid rows queryable | `tests/data/test_ingest.py`, `tests/data/test_transaction_model.py`; e2e `test_cli_ingest_rejects_malformed_and_counts`, `test_cli_ingest_is_idempotent_duplicates_counted`, `test_api_ingest_endpoint_real`; live CLI ingest counts | PASS |
| AC3 | train writes model file and metrics JSON; ROC-AUC ≥ 0.85 | `tests/ml/test_train.py`, `tests/ml/test_cli_pipeline.py`; e2e `test_cli_train_produces_model_file_metrics_and_auc`; the live 20k run clears the threshold | PASS |
| AC4 | score returns p in [0,1], band, ≥3 SHAP | `tests/ml/test_scoring*.py`, `tests/api/test_transactions_scoring.py`; e2e `test_flagged_queue_detail_and_scoring`, `test_adhoc_score_of_unseen_unicode_customer`; live score: 5 SHAP | PASS |
| AC5 | retrain creates a new version, prior version retained | `tests/ml/test_registry.py` (`test_versions_are_immutable_and_kept`, concurrency); e2e `test_retrain_creates_new_version_prior_retained` | PASS |
| AC6 | RAG returns relevant chunks with sources (ATO query gives ATO policy) | `tests/rag/test_rag.py::test_account_takeover_query_returns_ato_policy_top3`; e2e `test_policy_search_account_takeover_returns_ato_policy`; live search: top 4 = `account_takeover_policy.md` | PASS |
| AC7 | investigation reaches `awaiting_approval` with recommendation and evidence; nothing final without a human | `tests/agent/test_workflow.py`, `tests/api/test_investigations.py`; e2e approve and reject journeys; live: `decision null`, `final_action null` until approval | PASS |
| AC8 | approve/reject resumes; report has decision, citations, SHAP; audit logged | `tests/agent/test_finalize_recovery.py`, `tests/reports/test_markdown.py`; e2e journeys and override test; live report and audit trail | PASS |
| AC9 | works with Ollama stopped; uses the LLM when available | Offline: `test_works_end_to_end_with_real_ollama_client_and_server_unreachable`, e2e `test_workflow_falls_back_when_ollama_provider_unreachable`. Live: `test_live_ollama_narrative_smoke` PASSED (`narrative_source == "llm"`) | PASS |
| AC10 | mutating endpoints need a key (401/403); 422 validation | `tests/api/test_auth_and_app.py`, `tests/api/test_review_n_fixes.py`; e2e `test_missing_key_401_wrong_key_403`, `test_no_state_change_without_key`, `test_*_422`; live 401/403/422 | PASS |
| AC11 | Streamlit UI talks to the API (all views) | `tests/ui/test_pages.py`, `test_components.py`, `test_api_client.py`, `test_transport_security.py` (Streamlit AppTest plus client); e2e `test_ui_api_client_against_real_api` | PASS (automated). A live browser session was NOT RUN (out of scope by instruction). |
| AC12 | one-command setup and run; suite passes without Ollama or network | `Makefile` (`setup`, `demo`, `api`, `ui`, `test`); full suite passes with the live test skipped; CLI pipeline and API ran from the scripts' entry points | PASS (`scripts/setup.sh` itself was not re-run, because `.venv` already existed) |
| AC13 | AWS design and Terraform present, never applied | `docs/AWS_DESIGN.md` and `infra/aws/README.md` state "never applied"; `infra/aws/{modules,environments}` present | PASS for presence. **Terraform NOT VALIDATED**: the CLI is not installed, so `fmt`, `validate` and `plan` were not run. No AWS resources were created. |
| AC14 | no secrets in repo; `.env.example`; security audit | `.env.example` present; `.env` is git-ignored (`git check-ignore .env`); `git grep` for AWS key, `sk-` and private-key patterns found no hits; `docs/SECURITY_REPORT.md` (2026-11-26, verdict PASS, 0 Critical/High/Medium) | PASS |

Summary: **14 / 14 PASS.** AC11 (live browser) and AC13 (Terraform validation) are partial, as noted. No AC is FAIL.

## 9. Defects found

**None in this run.** Every observed behaviour matched the PRD and the ARCHITECTURE.md contracts. For example, the 404 for a report before a decision is the documented contract, and a second decision returns 409.

## 10. Known limitations

- All data is synthetic, generated with a fixed seed. Model metrics are not evidence of real-world fraud performance.
- The AWS deployment is design-only. Terraform has never been applied, and here not even `fmt` or `validate` was run, because `terraform` is not installed. No cloud resources exist. Cost is $0.
- The live LLM coverage is one smoke test on `llama3.2:3b` plus the template-fallback path. LLM output quality was not evaluated beyond schema validation.
- The live API run used the template LLM and hashing embedder (forced offline). Retrieval with Ollama `nomic-embed-text` embeddings in the live API was not exercised in this run.
- The Streamlit UI was not started. It is covered only by AppTest and client tests.

## 11. Not run

| Item | Reason |
|---|---|
| Live prompt-injection evaluation against llama3.2:3b | 8 GB RAM limit; only the one live smoke was authorised. Deterministic injection tests passed offline. |
| Live Streamlit UI session | Excluded by instruction. UI test suite passed instead. |
| `terraform fmt` / `validate` / `plan` | Terraform CLI not installed. Never `apply`. |
| `scripts/setup.sh` / `make demo` from scratch | Existing `.venv` reused; the pipeline was run step by step through the CLI instead (section 5). |
