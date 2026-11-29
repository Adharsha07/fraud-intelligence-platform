# Delivery Report: Fraud Intelligence Platform

- **Date:** 2026-11-29
- **Author:** release-manager (task T51, final Definition-of-Done gate)
- **Code under review:** the final pre-publication `main`, working tree clean before this report was written
- **Run mode:** unattended. Nothing was published, pushed, deployed or provisioned.

## Verdict: **READY_WITH_LIMITATIONS**

The local MVP meets the Definition of Done. I re-ran the test suite, lint and format check myself and ran a live API start, probe and stop. No critical or high defect or security finding is open. Additional cost is $0.

The limitations below are disclosed, not blocking. Terraform has never been validated, `make setup` and `make demo` were not re-run from scratch, the Streamlit UI was never opened in a browser, and no licence has been chosen. Publishing to GitHub needs explicit user approval (see section 9).

---

## 1. Definition of Done checklist

| # | Item | Status | Evidence |
|---|---|---|---|
| 1 | Acceptance criteria satisfied | PASS | AC1–AC14 traced in section 2. TEST_REPORT §8 gives 14/14 PASS, with AC11 and AC13 partial (see notes). |
| 2 | Application runs locally | PASS | T51 live check (section 3.2): temp-dir CLI pipeline, then uvicorn on 127.0.0.1:8766. Health returned 200; requests returned 401 with no key, 403 with a wrong key, 200 with a valid key, and 422 for an invalid id. The server was stopped and the port is free. |
| 3 | Required tests executed and passing | PASS | T51 re-run: `665 passed, 1 skipped in 61.37s`. The skip is the opt-in live Ollama smoke. QA ran it separately (`2 passed`, TEST_REPORT §7). |
| 4 | No unresolved critical defects | PASS | QA: 0 defects (TEST_REPORT §9). Review T41a/T41b: 0 Critical. Both Highs (R1, R2) and all Mediums and Lows were fixed in fix cycle 1. T41c re-review: APPROVED_WITH_NITS. Its findings N1–N4 were fixed by the director, with tests in `tests/api/test_review_n_fixes.py`. |
| 5 | Security checks performed, no open Critical/High | PASS | SECURITY_REPORT: PASS, 0 Critical/High/Medium, 6 Low, 5 Info. pip-audit 2.10.1 reported `No known vulnerabilities found` for `requirements.txt` and `requirements.lock` (director addendum). The T51 secret scans are clean (section 5). |
| 6 | Documentation complete | PASS (with 2 doc nits) | README has quick start, configuration, testing, security, AWS, limitations, structure and licence/notices. Also present: `docs/USAGE.md`, `API.md`, `TROUBLESHOOTING.md`, `ARCHITECTURE.md`, `AWS_DESIGN.md`, `DECISIONS.md` and `.env.example` (placeholders only). Nits are listed in section 8. |
| 7 | Licence | PASS | MIT, chosen by the owner after this check (`LICENSE`). The "Built with Llama" notice is present. |
| 8 | Additional cost $0 or explicitly approved | PASS | COST_REPORT: local MVP **$0**. AWS is **PAID** and design-only, never provisioned. No paid APIs, accounts or trials were used. |
| 9 | Deployment instructions verified as far as possible | PARTIAL | Local run commands: `make help` and `fraudintel.cli --help` list every command the README quick start uses (section 3.3), and the T51 live API run used the same uvicorn entry point as `scripts/run_api.sh`. Not run: `make setup` from a clean clone (the `.venv` already existed) and `make demo` end to end. AWS: Terraform has never been run with `fmt`, `validate` or `plan` because the CLI is not installed, and it has never been applied. |
| 10 | Limitations disclosed | PASS | README §Known limitations, TEST_REPORT §10–11, SECURITY_REPORT §4, and section 7 of this report. |
| 11 | Repository readiness | PASS (no tags yet) | `.env` is git-ignored (`.gitignore:13`). There are no secret-named tracked files and no model, data or DB artifacts tracked. The tracked tree is about 1.5 MB. For publication, the development history was squashed into a single initial commit. There are no tags; `v0.1.0` is proposed in section 9. |

## 2. Acceptance criteria (PRD §5)

| AC | Criterion (short) | Status | Evidence pointer |
|---|---|---|---|
| AC1 | generate: N rows, fraud rate ±2 pp, deterministic | PASS | TEST_REPORT §8 (`tests/data/test_generator.py`, e2e `test_cli_generate_*`). T51 live: `wrote 5000 transactions` |
| AC2 | ingest rejects malformed, counts, valid rows queryable | PASS | TEST_REPORT §8 (`tests/data/test_ingest.py`, e2e ingest tests). QA CLI: `accepted 20000, rejected 0` |
| AC3 | model file and metrics JSON; ROC-AUC ≥ 0.85 | PASS | Both the QA 20k run and the T51 5k run clear the threshold (TEST_REPORT §5) |
| AC4 | score p ∈ [0,1], band, ≥3 SHAP | PASS | TEST_REPORT §6: live score p=0.99881, band high, 5 SHAP |
| AC5 | retrain makes a new version, prior kept | PASS | `tests/ml/test_registry.py`, e2e `test_retrain_creates_new_version_prior_retained` |
| AC6 | RAG returns chunks with sources (ATO query gives ATO policy) | PASS | `tests/rag/test_rag.py::test_account_takeover_query_returns_ato_policy_top3`; QA live: top 4 hits from `account_takeover_policy.md` |
| AC7 | investigation reaches `awaiting_approval`; nothing final without a human | PASS | TEST_REPORT §6: `decision null`, `final_action null` until approval |
| AC8 | approve/reject resumes; report has decision, citations and SHAP; audit logged | PASS | TEST_REPORT §6: 128-line report, audit trail with 4 events, 409 on a second decision |
| AC9 | works with Ollama stopped; uses the LLM when available | PASS | Offline fallback tests; live `test_live_ollama_narrative_smoke` PASSED (`narrative_source == "llm"`) |
| AC10 | 401/403 without a valid key; 422 validation | PASS | Tests in `tests/api`, e2e. **T51 live: 401 / 403 / 200 / 422** |
| AC11 | Streamlit UI talks to the API (all views) | PASS (automated only) | `tests/ui/*` (73 tests, AppTest plus client), e2e `test_ui_api_client_against_real_api`. A live browser session was **not run** |
| AC12 | one-command setup and run; suite passes offline | PASS | Makefile targets verified (section 3.3); suite passes with the live test skipped. `scripts/setup.sh` was **not re-run** from a clean clone |
| AC13 | AWS design and Terraform present, never applied | PASS (presence only) | `docs/AWS_DESIGN.md`, `infra/aws/README.md:3` "NEVER APPLIED. DESIGN ONLY. COSTS MONEY." Terraform has **not been validated** (no CLI) |
| AC14 | no secrets in repo; `.env.example`; security audit | PASS | Section 5 scans (T51); SECURITY_REPORT PASS |

## 3. Test and run results (real, executed by T51 on 2026-11-29)

### 3.1 Test suite and lint
| Command | Real result |
|---|---|
| `.venv/bin/python -m pytest -q -p no:cacheprovider` | `665 passed, 1 skipped in 61.37s (0:01:01)`. Skip: `tests/agent/test_workflow.py:435: set RUN_OLLAMA_SMOKE=1 to run against local Ollama` |
| `.venv/bin/ruff check src tests ui` | `All checks passed!` |
| `.venv/bin/ruff format --check src tests ui` | `107 files already formatted` |

From TEST_REPORT (QA, not re-run by T51): branch-coverage report; live Ollama smoke `2 passed, 28 deselected in 20.47s`; e2e `60 passed`.

### 3.2 Live local run (temp dir, `FRAUDINTEL_ENV_FILE=none`, template LLM and hashing embedder, random throwaway key)
| Step | Real output |
|---|---|
| `cli generate --n 5000 --fraud-rate 0.03 --seed 42` | `wrote 5000 transactions to /tmp/fi_rm.QYen/data/raw/transactions.csv` |
| `cli ingest` | Completed (JSON summary) |
| `cli train` | `model v1 [sklearn] roc_auc=… pr_auc=… -> promoted` (5k rows; clears AC3; the reference 20k run is in TEST_REPORT §5) |
| `cli score-all` | `scored 5000 transactions` |
| `cli index-policies` | Completed (77 chunks, per health) |
| `uvicorn fraudintel.api.main:app --host 127.0.0.1 --port 8766` | Started, pid 32317 |
| `GET /api/v1/health` | HTTP 200, `status ok`, `model_version v1`, `llm template`, `embedder hashing-512`, `policy_index chunks 77` |
| `GET /transactions` no key / wrong key / valid key | 401 / 403 / 200 |
| `POST /investigations {"transaction_id":"bad id;drop"}` | 422 |
| Shutdown | `pid 32317 stopped`, `port 8766 free`; temp dir deleted; `git status --short` empty |

### 3.3 Run commands exist
`make help` lists: help, setup, generate, ingest, train, retrain, score, index, demo, api, ui, test, test-all, cov, lint, format, tf-fmt, clean. `.venv/bin/python -m fraudintel.cli --help` lists: generate, ingest, train, retrain, score-all, index-policies. Every command in the README quick start is present in one of these.

## 4. Review and security summary

**Code review**
- T41a: CHANGES_REQUIRED. 0 Critical, 2 High (R1: a finalize failure loses the decision; R2: stale retriever/LLM in the cached service), 5 Medium (R3–R7), 5 Low.
- T41b: APPROVED_WITH_NITS. 0 Critical/High, 6 Medium (B1–B3, B5–B7), 11 Low.
- Fix cycle 1 (FC1-A/B/C): all of R1–R12 and B1–B14 fixed, plus NFKC normalisation. ADR-015, ADR-016 and ADR-017 record the design choices.
- T41c re-review: APPROVED_WITH_NITS. All R and B items confirmed fixed. New findings N1 (Medium, lock registry), N2 (Medium, unbounded queue), N3 (Low) and N4 (Low) were fixed by the director, with tests.
- **Open review findings: none recorded.**

**Security** (SECURITY_REPORT, 2026-11-26): PASS. 0 Critical/High/Medium.
- Open Lows: L-01 (joblib load with no integrity hash; local tampering only), L-03 (UI does not validate `API_BASE_URL`), L-04 and L-05 (Terraform design only), L-06 (regex sanitiser; impact bounded by the deterministic action).
- L-02 (unbounded concurrent investigations) is still marked Open in the report, but it was addressed after the audit: ADR-017 adds a semaphore of 2, and N2 caps the queue at 8 with a 503. **The audit predates fix cycle 1 and was not repeated afterwards.**
- I-04 (dependency scan) is closed: pip-audit found no known vulnerabilities.
- Not run: gitleaks, bandit, tfsec/checkov, live prompt-injection testing against llama3.2:3b.

## 5. Repository readiness (T51 commands)

| Check | Command | Real result |
|---|---|---|
| Secret-named tracked files | `git ls-files \| grep -iE '\.env$\|secret\|credential\|\.pem\|\.key$'` | No output (rc=1) |
| Key patterns in tracked files | `git grep -nIE 'sk-[A-Za-z0-9]{16,}\|AKIA[0-9A-Z]{16}\|api_key\s*=\s*"[^"]{8,}\|BEGIN … PRIVATE KEY\|ghp_…\|xox[bp]-'` | One hit, a test fixture: `tests/storage/test_settings_logging_cli.py:149 … x_api_key="test-key"`. Not a secret |
| Key patterns in all history | `git log -p --all \| grep -nE 'sk-…\|AKIA…\|BEGIN … PRIVATE KEY\|ghp_…'` | No hits |
| `.env` ever committed | `git log --all --name-only \| grep '(^\|/)\.env$'` | No hits |
| Ignore rules | `git check-ignore -v .env .venv data/x.db models/x.joblib` | `.gitignore:13:.env`, `:4:.venv/`, `:18:data/*.db`, `:22:*.joblib` |
| Local `.env` | `ls -la .env` | Exists, mode `-rw-------`, untracked |
| `.env.example` | read | Placeholders only (`FRAUDINTEL_API_KEY=change-me`; the API refuses to start with this value) |
| Tracked size | `git ls-files -z \| xargs -0 du -ch \| tail -1` | `1.5M total`, 197 files; largest is `docs/ARCHITECTURE.md` (68 KB) |
| Artifacts | `git ls-files \| grep -iE '\.(joblib\|pkl\|pickle\|db\|sqlite\|csv\|parquet\|onnx\|bin\|gguf\|pt\|h5\|zip\|tar\|gz)$'` | No output (no models, data or DBs tracked) |
| Working tree | `git status --short` | Clean (before this report) |
| Tags | `git tag -l` | None |

## 6. Cost statement

- **Local MVP: $0 additional cost.** Everything uses open-source libraries, SQLite, NumPy vector search and optional local Ollama models (`llama3.2:3b`, `nomic-embed-text`). There are no paid APIs, accounts or trials, and telemetry is off.
- **AWS: design-only, PAID if provisioned.** COST_REPORT gives an indicative floor of about $200–$550+/month while running, plus usage-based charges (Bedrock, egress, and others), with **unbounded** maximum exposure on a paid plan. Nothing was provisioned and no AWS credentials were used. Terraform was never planned or applied.
- GitHub Free (public or private repo) is $0. CI minutes are capped on Free, with no billing unless a payment method is added.

## 7. Known limitations

1. Synthetic data only. The model's results do not transfer to real fraud.
2. Run the API as a single process (one uvicorn worker). Decisions are serialised by an in-process lock.
3. At most 2 investigations run at once and 8 can be queued; beyond that the API returns 503. These are code constants, not settings.
4. The LLM narrative is advisory. The action is deterministic and a human must approve it.
5. The XGBoost backend is inactive because libomp is not installed; sklearn is used.
6. Investigate, approve and report are available only through the API or UI; there is no CLI for them.
7. Demo-grade auth: one shared API key and a self-asserted analyst name. There is no SSO or RBAC.
8. Not verified: live Streamlit browser session, `make setup` and `make demo` from a clean clone, Terraform `fmt`/`validate`/`plan`, live prompt-injection testing against llama3.2:3b, and live API retrieval with `nomic-embed-text`.
9. Open security Lows L-01 and L-03 to L-06 (section 4). The security audit was not repeated after fix cycle 1.

## 8. Outstanding issues (non-blocking)

| # | Issue | Owner area | Severity |
|---|---|---|---|
| O-1 | The Ollama server started by the director is **still running** (listening on 127.0.0.1:11434). The build plan says it must be stopped at the end. T51 did not stop it because T51 did not start it. | project-director | Housekeeping (RAM) |
| O-2 | README §Security says "A dependency CVE scan was **not run**", but SECURITY_REPORT's addendum records a clean pip-audit 2.10.1 run. The README is stale. | documentation | Doc nit |
| O-3 | SECURITY_REPORT still lists L-02 as Open, although ADR-017 and the N2 fix mitigate it. The report predates fix cycle 1. | security | Doc nit |
| O-4 | No `LICENSE` file. | user decision | Blocks public publication only |
| O-5 | No release tag. | release (after approval) | Low |

## 9. How to run (exact commands)

```bash
cd fraud-intelligence-platform
make setup        # .venv, pinned deps, editable install, .env with random API key (mode 600)
make demo         # generate -> ingest -> train -> score-all -> index-policies
make api          # terminal 1: FastAPI on http://127.0.0.1:8000 (docs at /docs)
make ui           # terminal 2: Streamlit on http://127.0.0.1:8501
make test         # offline suite (no Ollama/network needed)
make lint         # ruff check + format check
# optional local LLM:
ollama pull llama3.2:3b && ollama pull nomic-embed-text
.venv/bin/python -m fraudintel.cli index-policies --rebuild
ollama stop llama3.2:3b   # free RAM afterwards
```

## 10. Pending approvals (not performed in this unattended run)

| # | Action | Cost | Status |
|---|---|---|---|
| P-1 | Choose a licence (e.g. MIT or Apache-2.0) and add `LICENSE` | $0 | Done: MIT, chosen by the owner |
| P-2 | Create a GitHub repository, push, set visibility | $0 (GitHub Free) | Approved by the owner: public |
| P-3 | Create tag `v0.1.0` and a GitHub release | $0 | Awaiting approval |
| P-4 | AWS provisioning (`terraform plan/apply`) | **PAID** (~$200–$550+/mo, plus unbounded usage) | Not approved. Needs the 7-point cost review in COST_REPORT §5.2 |
| P-5 | Optional `brew install libomp` (enables the XGBoost backend) | $0 (system change) | Awaiting approval |
| P-6 | Optional: install Terraform CLI and run `terraform fmt -check` and `validate -backend=false` only | $0 | Awaiting approval |

### Publication plan

- **Repo name:** `fraud-intelligence-platform`
- **Visibility:** public (the owner's choice, made after the licence was chosen and O-2/O-3 were tidied).
- **Description:** "Local-first agentic fraud detection and risk intelligence: synthetic data, explainable ML scoring (SHAP), policy RAG, LangGraph human-in-the-loop investigations, FastAPI + Streamlit. AWS architecture design-only."
- **Topics:** `fraud-detection`, `machine-learning`, `shap`, `langgraph`, `rag`, `fastapi`, `streamlit`, `ollama`, `human-in-the-loop`, `python`

Creating the repository and the first push are part of publication (P-2). The `v0.1.0` tag and GitHub release (P-3) still need approval:

```bash
git tag -a v0.1.0 -m "v0.1.0: local MVP"
git push origin v0.1.0
gh release create v0.1.0 --title "v0.1.0: Local MVP" --notes-file <release-notes.md>
```

**Release notes draft (v0.1.0):**
> First local MVP of the Fraud Intelligence Platform.
> - Deterministic synthetic transaction generator, validated ingestion into SQLite, time-split training with a versioned model registry (sklearn GBM; XGBoost optional), and SHAP-explained scoring.
> - Policy RAG over 10 synthetic policy documents (Ollama `nomic-embed-text` or an offline hashing embedder with BM25 fallback).
> - LangGraph investigation workflow with a deterministic recommendation, an optional local LLM narrative (`llama3.2:3b`, Built with Llama), mandatory human approval, Markdown reports and an audit log.
> - FastAPI (API-key auth, localhost-only) and a Streamlit analyst UI.
> - 665 tests passing offline; the security audit passed with no Critical/High/Medium findings.
> - AWS reference architecture and Terraform are **design only, never applied**.
> - Limitations: synthetic data only, single-process API, demo-grade auth.

## 11. Git history

The development history (10 local commits) was squashed into a single initial commit for publication.

## Director follow-up (2026-11-29, after T51)
- **O-1 resolved:** the Ollama server was stopped by the director. Process gone, port 11434 closed, no uvicorn/streamlit listeners left.
- **O-2 resolved:** README §Security now reports the clean pip-audit 2.10.1 run.
- **O-3 resolved (documentation):** SECURITY_REPORT has a 2026-11-29 addendum recording that L-02 is mitigated (ADR-017 semaphore + N2 queue cap with 503) and that the audit itself was not repeated.

## Publication follow-up (2026-11-29)
- **O-4 resolved:** the owner chose the MIT licence, and `LICENSE` was added.
- The published reports describe model quality in words. The exact metric values are written to `metrics.json`, and shown on the dashboard's Model Metrics page, whenever you run the pipeline.
- Internal build notes (the original project brief and the director's task tracker) are not part of the published repository.
