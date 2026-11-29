# Usage Guide

A full walkthrough: build the data and model with the CLI, run an investigation through the API, then do the same in the UI. Every command below exists in the `Makefile`, `scripts/` or `fraudintel.cli`. Run them from the repository root.

## 1. Setup (once)

```bash
make setup
```

`scripts/setup.sh` creates `.venv` (Python 3.11 or 3.12), installs the pinned requirements, installs `fraudintel` in editable mode, and creates `.env` from `.env.example` with a random `FRAUDINTEL_API_KEY` (file mode 600, key never printed). Running it again is safe: an existing `.env` is left unchanged.

## 2. Offline pipeline (CLI)

`make demo` runs all five steps in order (`scripts/demo.sh`). The individual commands are:

| Step | Make target | CLI command | What it does |
|---|---|---|---|
| Generate | `make generate` | `.venv/bin/python -m fraudintel.cli generate --n 20000 --fraud-rate 0.03 --seed 42 --out data/raw/transactions.csv` | Writes a deterministic synthetic CSV (same seed gives a byte-identical file) |
| Ingest | `make ingest` | `.venv/bin/python -m fraudintel.cli ingest data/raw/transactions.csv` | Validates each row. Invalid rows are rejected and counted, valid rows are upserted into `data/app.db` |
| Train | `make train` | `.venv/bin/python -m fraudintel.cli train` | Trains a new model version (`artifacts/models/vN/`) and always promotes it |
| Retrain | `make retrain` | `.venv/bin/python -m fraudintel.cli retrain` | Trains vN+1 and promotes it only if it is better (`--promote always` to force). Earlier versions are kept |
| Score | `make score` | `.venv/bin/python -m fraudintel.cli score-all` | Batch-scores every ingested transaction, which fills the flagged queue |
| Index | `make index` | `.venv/bin/python -m fraudintel.cli index-policies` | Chunks and embeds `data/policies/*.md` (Ollama `nomic-embed-text` if reachable, else the hashing embedder). `--rebuild` re-embeds every chunk |

Make variables: `make generate N=5000 FRAUD_RATE=0.05 SEED=7 CSV=data/raw/small.csv`, then run `make ingest CSV=data/raw/small.csv` with the same `CSV`. `make demo` reads the same names from the environment.

To demonstrate ingestion validation, append malformed rows (negative amount, bad currency, missing id, naive timestamp, bad latitude):

```bash
.venv/bin/python -m fraudintel.cli generate --n 1000 --invalid-rate 0.02 --out data/raw/with_errors.csv
.venv/bin/python -m fraudintel.cli ingest data/raw/with_errors.csv
```

Results from the QA run, as summarised in TEST_REPORT §5 (20,000 rows, seed 42, offline providers). The exact console format may differ, for example `ingest` prints the report as JSON:

```
generate        -> wrote 20000 transactions
ingest          -> received 20000, accepted 20000, rejected 0, duplicates 0
train           -> model v1 [sklearn] roc_auc=<value> pr_auc=<value> -> promoted
score-all       -> scored 20000 transactions
index-policies  -> documents 10, chunks 77, embedder hashing-512, dim 512
```

Your numbers may differ if you change the seed, size or backend.

## 3. Start the servers

```bash
make api     # terminal 1: uvicorn on http://127.0.0.1:8000 (one worker)
make ui      # terminal 2: Streamlit on http://127.0.0.1:8501
```

Interactive API docs: <http://127.0.0.1:8000/docs>. Stop either server with Ctrl-C.

Optional: start Ollama and pull `llama3.2:3b` and `nomic-embed-text` (see the README). The API picks up Ollama when it becomes available, without a restart (ADR-015). The availability probe is cached for 30 seconds.

## 4. API walkthrough (curl)

All paths are under `/api/v1`. Every endpoint except `/health` needs the `X-API-Key` header. Load the key from `.env` into your shell without printing it:

```bash
export FRAUDINTEL_API_KEY="$(grep '^FRAUDINTEL_API_KEY=' .env | cut -d= -f2-)"
BASE=http://127.0.0.1:8000/api/v1
H="X-API-Key: $FRAUDINTEL_API_KEY"
```

**Health (no key):**

```bash
curl -s $BASE/health
```

**Flagged queue (sorted by probability, highest first):**

```bash
curl -s -H "$H" "$BASE/transactions?flagged=true&risk_band=high&limit=5"
```

**Detail and re-score one transaction:**

```bash
curl -s -H "$H" $BASE/transactions/TXN-00009388
curl -s -X POST -H "$H" $BASE/transactions/TXN-00009388/score
```

Transaction IDs depend on your generated data. Pick one from the queue.

**Start an investigation.** It returns `202` immediately and runs in the background:

```bash
curl -s -X POST -H "$H" -H "Content-Type: application/json" \
  -d '{"transaction_id":"TXN-00009388"}' $BASE/investigations
# -> {"investigation_id":"INV-xxxxxxxxxxxx","status":"running",...}
```

**Poll** until `status` is `awaiting_approval` (or `failed`):

```bash
INV=INV-xxxxxxxxxxxx
curl -s -H "$H" $BASE/investigations/$INV
```

While the investigation is awaiting approval, the response includes the `score` (with SHAP contributions), `history_summary`, `evidence` (policy chunks), `narrative` with its `narrative_source` (`llm` or `template`), and the deterministic `recommendation`. `decision` and `final_action` are still `null`.

**Decide.** There are three options:

```bash
# approve the recommended action
curl -s -X POST -H "$H" -H "Content-Type: application/json" \
  -d '{"decision":"approve","analyst":"analyst.one","notes":"Matches ATO policy"}' \
  $BASE/investigations/$INV/decision

# reject (final action becomes "clear"; notes of at least 5 characters are required)
#   -d '{"decision":"reject","analyst":"analyst.one","notes":"Customer confirmed the purchase"}'

# override with a different action (final_action is required)
#   -d '{"decision":"override","analyst":"analyst.one","final_action":"step_up_auth","notes":"..."}'
```

Actions: `clear`, `monitor`, `step_up_auth`, `block_card_and_contact_customer`, `escalate_to_compliance`. The response is the `completed` investigation. A second decision returns `409`.

**Report** (Markdown; returns `404` until the investigation is completed):

```bash
curl -s -H "$H" -o $INV.md $BASE/investigations/$INV/report
curl -s -H "$H" "$BASE/investigations/$INV/report?inline=true"   # inline disposition
```

The report is also written to `reports/generated/<investigation_id>.md`.

**Audit trail:**

```bash
curl -s -H "$H" "$BASE/audit?investigation_id=$INV"
# events: investigation_started, awaiting_approval, decision_recorded, report_generated
```

**Policy search and model metrics:**

```bash
curl -s -G -H "$H" --data-urlencode "q=account takeover new device" --data-urlencode "k=4" $BASE/policies/search
curl -s -H "$H" $BASE/model/metrics
curl -s -H "$H" $BASE/model/versions
```

See [API.md](API.md) for every endpoint, schema and error code.

## 5. UI walkthrough

Open <http://127.0.0.1:8501>. The UI reads `FRAUDINTEL_API_KEY` and `FRAUDINTEL_API_BASE_URL` from the environment or `.env`, and never displays the key. The sidebar shows the API status.

| Page | What you can do |
|---|---|
| **Flagged queue** (home) | Filter by *All flagged*, *High risk*, *Medium risk* or *All transactions*, page through results (25–200 rows), select a row and open it |
| **Transaction Detail** | Transaction facts, customer history summary, latest score with a SHAP chart, **Score now**, and **Start investigation** |
| **Investigations** | List and select investigations. A running investigation refreshes itself every 3 seconds. When it reaches `awaiting_approval` you see the recommendation, narrative (labelled "Drafted by the local LLM - verify before relying on it" or as template-generated) and cited evidence. Choose approve, reject or override, enter the analyst name and notes, and submit. Completed investigations offer a report download |
| **Model Metrics** | Metrics per model version (ROC-AUC, PR-AUC, precision, recall, F1, threshold), confusion matrix, global feature importance (mean absolute SHAP) |
| **Policy Search** | Free-text search over the indexed policy documents, with example queries. Shows source, section, score and retrieval mode (`vector` or `lexical`) |

## 6. Housekeeping

```bash
make clean          # delete generated CSVs, SQLite DBs, models, reports, caches (keeps data/policies and .env)
ollama stop llama3.2:3b   # free RAM if you used Ollama
```
