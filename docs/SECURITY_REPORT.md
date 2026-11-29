# Security Report: Fraud Intelligence Platform (T42 / AC14)

- **Date:** 2026-11-26
- **Auditor:** security-auditor (read-only on application code; this file is the only one written)
- **Scope:** `src/fraudintel/**`, `ui/**`, `scripts/**`, `.env.example`, `.gitignore`, `.streamlit/config.toml`, git history, `infra/aws/**` (static review only; Terraform was never run, initialised or applied).
- **Method:** static review (grep/read) plus one live auth probe in an earlier run. No servers were started in this run, so none were left running.
- **Verdict:** **PASS.** 0 Critical, 0 High, 0 Medium, 6 Low, 5 Info. No finding blocks delivery.

---

## 1. Checks performed

| # | Area | Command / method | Real result |
|---|------|------------------|-------------|
| 1 | AuthN on routes (live) | Earlier audit run: requests to every protected route with no key and with a wrong key | 401 with no key, 403 with a wrong key, on every protected route. Not repeated in this run. |
| 2 | Secrets in tree | `git grep -nIiE "(api[_-]?key\|secret\|token\|password)\s*[=:]"` | Only `.env.example:9 FRAUDINTEL_API_KEY=change-me` (a placeholder), docs prose, test fixtures (`test-key`, plus `hunter2` inside a redaction test) and variable names. **No real secrets.** |
| 3 | Secrets in history | `git log -p \| grep -iE "sk-\|AKIA\|BEGIN .*PRIVATE"` | 6 hits, all false positives (prose such as `risk-` and `task-token`). A stricter rerun with `\bsk-[A-Za-z0-9]{16,}`, `AKIA[0-9A-Z]{16}`, `BEGIN [A-Z ]*PRIVATE KEY`, `ghp_`, `xox[bp]-` found **0 hits**. |
| 4 | `.gitignore` | read | Covers `.env`, `.env.*` (except `.env.example`), `*.pem`, `.streamlit/secrets.toml`, `*.tfvars`, `*.tfstate*`, `*.tfplan`, `*.joblib`, `*.pkl`, `artifacts/models/`, `data/*.db*`, `reports/generated/`. `git ls-files` shows only `.env.example` among env/key files. |
| 5 | Key generation / storage | `scripts/setup.sh:57-71`, `ls -l .env` | Uses `secrets.token_urlsafe(32)`, written inside Python (never in argv or stdout), file created `O_EXCL` with mode 0600. Local `.env` is `-rw-------`. |
| 6 | Startup refusal | `src/fraudintel/api/main.py:42-65,199` | `check_api_key` raises `ConfigurationError` if the key is empty or a placeholder (`change-me`, `changeme`, `change_me`, `your-api-key`, `placeholder`, `secret`) and warns if it is under 16 chars. It runs in the lifespan, so the app refuses to start. |
| 7 | Constant-time compare | `src/fraudintel/api/deps.py:337` | `secrets.compare_digest(api_key.encode(), expected.encode())`; 401 if missing (`:329`), 403 if wrong (`:338`). The router dependency applies to all routers except health (`main.py:233-243`). |
| 8 | Key never logged / rendered | `src/fraudintel/logging_setup.py:49-75`, `main.py:151-186`, `ui/api_client.py:199-207`, `ui/components.py:82-83` | A redaction filter masks the key value and sensitive-named extras. The request log records method/path/status/latency only, never headers. The UI repr and warnings show only `api_key_configured=True/False`. |
| 9 | Path traversal: report download | `routes/investigations.py:33,168-193`, `api/presenters.py:65-91`, `reports/markdown.py:199-212` | The path param is regex-validated (`^INV-[0-9a-f]{12}$`). A stored `report_path` is resolved and read only if `is_relative_to(reports_dir)`; the file name is server-generated. **Safe.** |
| 10 | Path traversal: model versions | `ml/registry.py:45,90-100,212-217`, `routes/model.py:22` | Version allowlist `^v([1-9][0-9]{0,8})$` is enforced in `version_dir()` and on registry.json contents. The model file name is a fixed class constant and is never read from file contents. The API is read-only (no train/promote/upload route). **Safe.** |
| 11 | Path traversal: policies | `rag/indexer.py:50-63` | Only `*.md` directly in `policies_dir`. Symlinks that resolve outside the dir are skipped and there is a per-file size cap. No URLs or uploads. **Safe.** |
| 12 | Unsafe deserialisation | `ml/backends.py:125` (`joblib.load`), `api/deps.py:175` (LangGraph `SqliteSaver`) | Loaded only from local trusted dirs; no network path can write them. No integrity check, see **L-01**. No other `pickle`/`yaml.load`/`torch.load` in `src/`. |
| 13 | SQL injection | grep for f-strings / `.format` / `%` near `execute()` in `storage/`, `agent/`, `rag/` | Every f-string SQL interpolates only module constants (`_COLS_SQL`, `_LATEST_SCORE_JOIN`, `?` placeholder lists, integer constants in PRAGMAs) or `WHERE` fragments built from constant strings (`transactions_repo.py:74-83`, `investigations_repo.py:104,164`). All values are bound with `?`. `risk_band` is coerced through the `RiskBand` enum. **No injection found.** |
| 14 | Prompt injection | `agent/rules.py:1-12`, `agent/nodes.py:177,207,274-283`, `agent/prompts.py:51-58,75-120,165-210` | **The recommended action is a pure function of score, patterns and amount (`rules.recommend`); the LLM never chooses it.** Retrieved text is fenced in `<evidence>`, and `sanitize()` neutralises fence/role tags, `### Instruction` headers and `<\|special\|>` tokens. The facts JSON escapes `</`. Model output is schema-validated, capped and HTML-stripped, and citations are filtered to allowed ids. Transaction fields are strictly typed (`extra="forbid"`, regex ids, enums, bounded floats/decimals, `domain/transaction.py:94-140`), so there is no free text to inject. |
| 15 | UI XSS | `grep unsafe_allow_html ui/` | One use only: `ui/components.py:55`, a static CSS constant. Untrusted LLM/policy/report text goes through `safe_markdown_text()` (`components.py:158-181`), which removes images, defangs links, escapes tags and `$`, and renders with `unsafe_allow_html=False`. Analyst notes are rendered via `st.text`. Streamlit XSRF protection is on and the server is bound to 127.0.0.1 (`.streamlit/config.toml`). |
| 16 | Input validation / limits | `api/schemas.py:149,211-212`, `routes/*.py` | 10 MiB body cap including chunked bodies (`main.py:40,71-148`); ingest at most `ingest_max_records` (5000); `limit`/`offset`/`k` bounded; query `q` 3-500 chars; analyst name regex with max 64; notes max 2000. |
| 17 | CORS / binding | `main.py:7`, `scripts/run_api.sh:15`, `scripts/run_ui.sh:22`, `config.py:81,193-205` | No CORS middleware (the UI calls the API server-side). uvicorn is hard-coded to `--host 127.0.0.1`, and Streamlit to `127.0.0.1`. The Ollama URL must be localhost unless `allow_remote_ollama=true`. |
| 18 | Error leakage | `api/errors.py` | 500s return a generic message (stack traces are logged, never returned). 422s strip echoed `input`/`url`. Only `investigation_id` is exposed from error context. |
| 19 | Terraform (static) | grep and read of `infra/aws/modules/**` | S3: Block Public Access (all four flags), SSE-KMS, versioning, TLS-only deny policy, Object Lock on audit. Aurora: `storage_encrypted`, CMK, `manage_master_user_password` (no password in TF/state), deletion protection. ECS: non-root `10001:10001`, `readonlyRootFilesystem`, `assign_public_ip=false`. Secrets come via Secrets Manager `valueFrom`. KMS `kms:*` appears only in key policies for the account root. All `s3:*` statements are `Deny` on insecure transport. No hard-coded credentials, no `*` IAM actions on Allow. Two Lows: **L-04**, **L-05**. |
| 20 | Privacy | `src/fraudintel/data/generator.py:1`, `git ls-files data` | The data is generated synthetically (deterministic seed); tracked `data/` contains only policy markdown. The generator has no names, emails, phones or card numbers (grep returned nothing); ids are synthetic patterns. Telemetry is off (`gatherUsageStats=false`, LangSmith unset). The LLM runs locally, so no data goes to third parties. |

## 2. Checks NOT performed

| Check | Reason |
|-------|--------|
| Dependency CVE scan (`pip-audit`, `osv-scanner`) | **Not run.** The tools are not installed (`.venv/bin/pip-audit` is absent, `osv-scanner` is not on PATH), and they were not installed during this unattended run. See I-04. |
| `gitleaks` | Not installed; replaced by the grep scans in rows 2-3. |
| `bandit` / SAST tool | Not installed; replaced by manual grep review. |
| Live re-probe of auth, size limit, traversal | Auth was probed live by the earlier run. Size limits and traversal were verified by code review only in this run. |
| `terraform validate` / `tfsec` / `checkov` | Not run (Terraform must never be run; scanners not installed). Static read only. |
| Adversarial prompt-injection testing against llama3.2:3b | Not run (would need the local model loaded). The design bounds the impact anyway (row 14). |

---

## 3. Findings

All findings are **verified by code reading** unless marked "potential". None blocks delivery.

| ID | Severity | Location | Description | Recommendation | Blocks delivery | Status |
|----|----------|----------|-------------|----------------|-----------------|--------|
| L-01 | Low | `src/fraudintel/ml/backends.py:125`; `src/fraudintel/ml/registry.py:198-217`; checkpoints DB via `src/fraudintel/api/deps.py:175` | `joblib.load` (pickle) runs on `artifacts/models/vN/model.joblib` with no integrity check. Anyone who can write to that directory (or to `data/checkpoints.db`) gets code execution in the API process. There is **no remote write path**: the API has no train/promote/upload route, and the version allowlist plus fixed filename prevent traversal. The risk is limited to local file tampering. | At `save()`, record the SHA-256 of the model file in `registry.json` / `features.json` and verify it before `joblib.load`. Optionally use `skops.io` with a trusted-types list. Keep `artifacts/` and `data/` owner-only (`chmod 700`). | No | Open |
| L-02 | Low | `src/fraudintel/api/routes/investigations.py:80-100` | No global cap on concurrent investigations. The only guard is one active investigation per transaction (409). An authenticated client can start one per transaction (thousands), each queueing scoring, RAG and Ollama calls in the threadpool. That means local resource exhaustion on an 8 GB machine. | Add a process-wide limit (e.g. a semaphore or a count of `RUNNING` rows; return 429/503 when over N=2-4). | No | Open |
| L-03 | Low | `src/fraudintel/config.py:83` (`api_base_url`), `ui/api_client.py:232` | The UI sends `X-API-Key` to whatever `FRAUDINTEL_API_BASE_URL` points at, and that value is not validated. A misconfigured remote `http://` URL would send the key in cleartext off-host. (Unlike `ollama_base_url`, which is localhost-restricted at `config.py:193-205`.) | Validate `api_base_url` the same way: localhost only unless explicitly allowed, and require `https` for non-local hosts. | No | Open |
| L-04 | Low | `infra/aws/environments/dev/variables.tf:49-53` | `ui_allowed_cidrs` defaults to `0.0.0.0/0`, so the UI ALB is internet-reachable by default. It is mitigated by Cognito authentication on the ALB, HTTPS with a TLS 1.3 policy, and an HTTP to HTTPS redirect (`compute/main.tf:350-370`). Design only, never applied. | Remove the default so the operator must supply CIDRs explicitly, or default to a documentation-only range and fail validation on `0.0.0.0/0`. | No (design only) | Open |
| L-05 | Low | `infra/aws/modules/compute/main.tf:310-313` | The internal API ALB listener is plain HTTP, so Cognito JWTs travel unencrypted inside the VPC (the code comment acknowledges this as a hardening follow-up). | Add an HTTPS listener with a private ACM certificate, or use ECS Service Connect with TLS. | No (design only) | Open |
| L-06 | Low (potential) | `src/fraudintel/agent/prompts.py:75-99` | The prompt-injection sanitiser is regex-based, and unusual encodings (homoglyph tags, zero-width characters inside `</evidence>`) may get past it. **Impact is bounded:** the action is deterministic (`rules.py`), citations are filtered to allowed ids, and output is HTML-stripped. Worst case is a misleading narrative shown to the analyst. | Normalise text (NFKC, strip zero-width/control chars) before `sanitize()`. Add tests with poisoned policy chunks. Keep the UI label that marks the narrative as advisory. | No | Open |
| I-01 | Info | `src/fraudintel/api/main.py:227-229` | `/docs` and `/openapi.json` are unauthenticated. They expose the schema only, on 127.0.0.1. | Disable them when `env != dev` (`docs_url=None`, `openapi_url=None`). | No | Accepted for local use |
| I-02 | Info | `src/fraudintel/api/routes/health.py:15-21` | Unauthenticated `/health` reveals app version, model version, LLM/embedder provider names and chunk count. No secrets or paths. | Acceptable locally. In the cloud design, keep `/health` minimal (status only). | No | Accepted |
| I-03 | Info | `src/fraudintel/api/main.py` | No security response headers (`X-Content-Type-Options`, `Cache-Control: no-store`). The API is JSON-only and localhost-only with no browser client, so the impact is negligible. | Add a small header middleware if the API is ever exposed. | No | Accepted |
| I-04 | Info | `requirements.txt` | Dependency CVE scan not performed (no scanner installed). Pins are exact and recent (fastapi 0.165.0, streamlit 1.67.0, langgraph-checkpoint 4.3.2, langgraph-checkpoint-sqlite 3.1.3, joblib 1.6.0, etc.). The langgraph-checkpoint(-sqlite) pins are above the versions affected by the publicly known 2025 serializer/SQLite-filter advisories. No obviously outdated pin was found, but **this is not a substitute for a scan.** | Before release, run `pip install pip-audit && pip-audit -r requirements.txt` (free, local). | No | Open (residual) |
| I-05 | Info | `src/fraudintel/reports/markdown.py:6,28-34,86-87` | Analyst notes and LLM text are embedded in downloadable Markdown reports. They are HTML-stripped and quoted, and table cells are pipe-escaped. A report opened in a third-party Markdown viewer could still render links. | None required; optionally defang links in reports as the UI does. | No | Accepted |

**Counts:** Critical 0 · High 0 · Medium 0 · Low 6 (one of them potential) · Info 5.

---

## 4. Residual risks

1. **Local host trust:** the whole local deployment relies on the macOS user account. Any local process running as the same user can read `.env` (mode 0600 protects only against other users), modify model artifacts (L-01), or call the API.
2. **Single shared API key:** no per-user identity locally. The analyst name in decisions is self-asserted (`schemas.py:211`), so the audit log is not non-repudiable. The AWS design moves identity to Cognito JWT `sub`.
3. **LLM narrative quality:** even without injection, llama3.2:3b can hallucinate. The narrative is advisory only, and the action and final decision are deterministic plus human-approved.
4. **Dependencies unscanned** (I-04).
5. **Terraform never validated or applied:** findings L-04 and L-05 and the design review are static only.

## Addendum (project director, 2026-11-26): dependency vulnerability scan
The scan gap I-04 is closed. pip-audit 2.10.1 (free, open source) was installed into an isolated throwaway venv at `/tmp/pipaudit-venv`, not into the project venv, and run against both pin files:
- `pip-audit -r requirements.txt` → `No known vulnerabilities found`
- `pip-audit -r requirements.lock` → `No known vulnerabilities found`

## Addendum (project director, 2026-11-29): status after fix cycle 1
This audit was not repeated after fix cycle 1. Changes that affect its findings:
- **L-02 (no cap on concurrent investigations): mitigated.** At most 2 investigation graphs run at once (`INVESTIGATION_SLOTS`, `src/fraudintel/api/deps.py`). At most 8 background jobs can be queued or running; beyond that, `POST /investigations` returns 503 `too_many_investigations` before any record is created (`src/fraudintel/api/routes/investigations.py`). Tests: `tests/api/test_container.py`, `tests/api/test_review_n_fixes.py`.
- **B6 (UI transport): fixed.** The UI HTTP client ignores proxy environment variables (`trust_env=False`) and refuses to send the API key over plain http to a non-loopback host (`ui/api_client.py`, tests in `tests/ui/test_transport_security.py`).
- Prompt hygiene was hardened: NFKC normalisation, removal of invisible/bidi characters, injective chunk-id encoding, and inert Markdown links in reports (`tests/agent/test_prompt_hygiene.py`).
- Full suite after these fixes: 665 passed, 1 skipped (re-run independently by QA and the release manager).
