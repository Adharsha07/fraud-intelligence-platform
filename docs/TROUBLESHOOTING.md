# Troubleshooting

Start with the health endpoint. It needs no API key and shows the model version, LLM provider, embedder and policy index size:

```bash
curl -s http://127.0.0.1:8000/api/v1/health
```

API logs go to the terminal running `make api`. Set `FRAUDINTEL_LOG_LEVEL=DEBUG` for more detail. The API key is always redacted from logs.

---

## Setup and startup

### `make setup` fails with "Python 3.11 or 3.12 is required"
The setup script looks for `python3.11`, `python3.12` or `python3` in the range 3.11 to 3.12. Install one of them (for example `brew install python@3.11`) and re-run `make setup`. Python 3.13 is not supported (`requires-python = ">=3.11,<3.13"`).

### `make demo` / `make api` / `make ui` says `.venv ... missing`
Run `make setup` first. The scripts call `.venv/bin/python`, `.venv/bin/uvicorn` and `.venv/bin/streamlit` directly.

### The API refuses to start (`ConfigurationError` about the API key)
`FRAUDINTEL_API_KEY` is empty or a placeholder (`change-me`, `changeme`, `your-api-key`, `placeholder`, `secret`, ...). Either:
- delete `.env` and run `make setup` again, which creates a new `.env` with a random key, or
- set your own long random value in `.env`: `FRAUDINTEL_API_KEY=your-long-random-key-here`.

A key shorter than 16 characters starts the API but logs a warning.

### Settings validation error at startup
Common causes:
- `FRAUDINTEL_OLLAMA_BASE_URL` points to a non-localhost host. That is only allowed with `FRAUDINTEL_ALLOW_REMOTE_OLLAMA=true`.
- An Ollama model name ends in `-cloud`. Cloud tags are rejected by design ($0 policy).
- `FRAUDINTEL_RISK_MEDIUM_THRESHOLD` is not lower than `FRAUDINTEL_RISK_HIGH_THRESHOLD`, or `CHUNK_OVERLAP` is not lower than `CHUNK_SIZE`.

### Port already in use (`[Errno 48] Address already in use`)
Find the process holding the port:

```bash
lsof -nP -iTCP:8000 -sTCP:LISTEN     # API
lsof -nP -iTCP:8501 -sTCP:LISTEN     # UI
```

Stop it (often an old `make api` in another terminal), or use another port. `scripts/run_api.sh` and `scripts/run_ui.sh` read the port from the **shell environment**, not from `.env`:

```bash
FRAUDINTEL_API_PORT=8001 make api
FRAUDINTEL_API_BASE_URL=http://127.0.0.1:8001/api/v1 FRAUDINTEL_UI_PORT=8502 make ui
```

---

## Model, data and index

### 503 `model_not_trained`
No model has been promoted yet. Scoring, `/model/metrics` and starting investigations need one. `/health` shows `"model_version": null`. Fix:

```bash
make ingest   # if not done yet (after make generate)
make train
make score    # fills the flagged queue
```

The API notices a newly promoted model (from `train` or `retrain`) without a restart.

### The flagged queue is empty
Either nothing was scored or nothing passes the threshold. Run `make score` (`score-all`) after training. Transactions are flagged at probability ≥ `FRAUDINTEL_RISK_MEDIUM_THRESHOLD` (0.30). Use the *All transactions* view in the UI to check that data was ingested.

### Policy index not built (empty evidence, empty policy search)
If `index-policies` has not run, `/policies` returns no documents, `/policies/search` returns `results: []` with `retrieval_mode: null`, and investigations still complete, but the report says "No policy evidence indexed or retrieved". Fix:

```bash
make index
```

The API picks up the new index on the next request (the investigation service is rebuilt when the index changes, ADR-015).

### Search shows `retrieval_mode: "lexical"` instead of `"vector"`
The index was built with Ollama `nomic-embed-text`, but Ollama is now unreachable, or the index and query embedders differ (for example you indexed with the hashing embedder and then started Ollama). The retriever falls back to BM25 and logs a warning. Either start Ollama again, or rebuild the index with the embedder you want to use:

```bash
.venv/bin/python -m fraudintel.cli index-policies --rebuild
```

### `ingest` reports rejected rows
This is expected for malformed input. Each rejected row is listed with its row index and the validation errors. Typical reasons are a non-positive amount, more than 2 decimal places, an unsupported currency, a bad ID format, a naive or future timestamp, or an out-of-range latitude. Re-ingesting the same file counts rows as `duplicates` and does not overwrite them.

---

## Ollama and the LLM

### Ollama not running: narratives say "template"
This is the designed fallback. With `FRAUDINTEL_LLM_PROVIDER=auto`, the app uses a deterministic template narrative when Ollama is unreachable, and investigations show `narrative_source: "template"`. Nothing else changes: recommendations come from deterministic rules either way. To use the LLM:

```bash
ollama serve                 # if the Ollama app is not already running
ollama pull llama3.2:3b
ollama pull nomic-embed-text
```

The API re-checks Ollama about every 30 seconds (`FRAUDINTEL_LLM_PROBE_TTL_S`) and switches without a restart. Check `/health`: `llm.provider` and `llm.available`.

### Model not pulled
If Ollama is up but `llama3.2:3b` is missing, the LLM call fails and the investigation falls back to the template. Run `ollama list` to see the installed models. Make sure `FRAUDINTEL_OLLAMA_CHAT_MODEL` matches an installed tag.

### Investigations are slow with Ollama
On an M2 with 8 GB RAM, a 3B model narrative takes roughly 10 to 40 seconds (the QA live smoke took about 20 seconds). The UI auto-refreshes the running investigation. To force the fast offline path, set `FRAUDINTEL_LLM_PROVIDER=template`.

---

## Investigations

### 409 "An active investigation already exists"
Only one `running` or `awaiting_approval` investigation is allowed per transaction. The 409 body includes the existing `investigation_id`. Open that one instead.

### 503 `too_many_investigations`
At most 2 investigations run at once and 8 can be queued or running. Wait for some to reach `awaiting_approval`, then retry. These limits are code constants in `src/fraudintel/api/deps.py`.

### 409 "not awaiting approval" on decision
The investigation was already decided (`completed`), is still `running`, or has `failed`. Poll `GET /investigations/{id}` first. Each investigation accepts exactly one decision.

### 503 `finalize_failed` on decision
Your decision was saved, but writing the report or audit rows failed (for example the reports directory is not writable or the disk is full). The investigation stays `awaiting_approval` with the decision attached. Fix the cause, then **submit the same decision again** to retry. A different decision is rejected with 409.

### Investigation stuck in `running` after a crash or restart
Background runs live inside the API process. At startup, investigations left in `running` are marked `failed` ("interrupted by restart"). Start a new investigation for the transaction. Investigations in `awaiting_approval` survive restarts because their checkpoint is on disk.

### Report returns 404
Reports exist only for `completed` investigations. Submit a decision first.

---

## UI

### UI shows API errors, or 401/403
- Start the API first (`make api`). The UI calls `FRAUDINTEL_API_BASE_URL` (default `http://127.0.0.1:8000/api/v1`).
- The UI and API must use the same `FRAUDINTEL_API_KEY`. Both read `.env` from the project root. If you exported a different key in the UI's shell, unset it.
- If you changed the API port, set `FRAUDINTEL_API_BASE_URL` to match (see "Port already in use").

---

## Memory (8 GB RAM)

- Run only one local LLM. `llama3.2:3b` (Q4) needs about 2 GB, and `nomic-embed-text` about 0.3 GB.
- Free memory when finished: `ollama stop llama3.2:3b`, then quit the Ollama app if you do not need it. Ollama also unloads models after the keep-alive (`FRAUDINTEL_OLLAMA_KEEP_ALIVE=5m`).
- Close other heavy apps (browser tabs, Docker Desktop) while training or running the LLM. No containers are needed.
- For quick experiments, generate less data: `make generate N=5000`.
- For lightweight demos, skip Ollama entirely (`FRAUDINTEL_LLM_PROVIDER=template`, `FRAUDINTEL_EMBEDDING_PROVIDER=hashing`).
- Run uvicorn with a single worker (the default in `scripts/run_api.sh`). More workers multiply memory use, and decision locking is per process.

---

## Database: stale WAL files, locks and resets

SQLite runs in WAL mode, so you will see `data/app.db-wal` and `data/app.db-shm` next to the database (and the same for `data/checkpoints.db`). They are normal. SQLite merges them into the main file on a clean close.

**"database is locked" or odd state after a crash:**
1. Stop every process that uses the DB: the API (Ctrl-C), the UI, and any running CLI command.
2. Check that nothing still holds the files: `lsof data/app.db data/checkpoints.db`.
3. Start the API again. SQLite recovers from the WAL automatically. **Do not delete `-wal` files while the database is in use**, because recent writes would be lost.

**Full reset** (deletes all generated data: CSVs, both databases, models, reports):

```bash
# stop the API and UI first
make clean
make demo
```

**Reset only the investigation workflow state** (keeps transactions and models): stop the API, then delete `data/checkpoints.db*`. Investigations still `awaiting_approval` can then no longer be resumed. A decision on one marks it `failed` with a 409, and you start a new investigation.
