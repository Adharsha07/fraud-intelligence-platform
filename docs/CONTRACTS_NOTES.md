# Contracts notes (T11, eng-a)

Quick reference for code that builds on the eng-a core modules. Source of truth is the code; this lists the public
surface and where it differs from `docs/ARCHITECTURE.md` §4/§7.

## `fraudintel.config`

```python
class Settings(BaseSettings)       # env_prefix="FRAUDINTEL_", .env loaded, extra="ignore", frozen=True
def get_settings() -> Settings     # lru_cache'd
def reset_settings() -> None       # == get_settings.cache_clear()
PROJECT_ROOT: Path; DEFAULT_ENV_FILE: Path; ENV_FILE_VAR = "FRAUDINTEL_ENV_FILE"  # "" / "none" disables dotenv
settings.api_key: SecretStr | None # blank -> None
settings.api_key_value -> str | None   # plain key for secrets.compare_digest; never log it
settings.is_test -> bool
settings.ensure_dirs() -> None     # mkdir data/models/reports/db parents
```

Fields (env var = `FRAUDINTEL_` + upper-case name). All of §7.1 plus the extras marked *:

| Group | Fields (default) |
|---|---|
| General | `env` (`dev`; `dev`/`test`/`prod`), `project_root`* (repo root) |
| API | `api_key` (None), `api_host` (127.0.0.1), `api_port` (8000), `api_base_url` (http://127.0.0.1:8000/api/v1), `api_max_page_limit`* (500), `ingest_max_records`* (5000), `ui_request_timeout_s`* (30) |
| Paths (absolute after validation; relative values resolve against `project_root`) | `data_dir`, `db_path`, `checkpoint_db_path`, `models_dir`, `reports_dir`, `policies_dir`, `raw_data_path`* (data/raw/transactions.csv) |
| Data | `seed` (42), `gen_n_transactions` (20000), `gen_fraud_rate` (0.03) |
| Model | `model_backend` (`auto`/`sklearn`/`xgboost`), `risk_medium_threshold` (0.30), `risk_high_threshold` (0.70), `shap_top_k` (5, ≥3), `promote_tolerance` (0.01), `sar_amount_threshold` (10000.0), `test_fraction`* (0.2) |
| LLM / embeddings | `llm_provider` (`auto`/`ollama`/`template`), `embedding_provider` (`auto`/`ollama`/`hashing`), `allow_remote_ollama` (False), `ollama_base_url` (http://localhost:11434), `ollama_chat_model` (llama3.2:3b), `ollama_embed_model` (nomic-embed-text), `ollama_timeout_s` (60), `ollama_connect_timeout_s`* (2), `ollama_keep_alive` (5m), `ollama_embed_keep_alive`* (1m), `llm_probe_ttl_s`* (30), `llm_max_retries`* (1), `llm_temperature`* (0.0), `hashing_embed_dim`* (512) |
| RAG | `rag_top_k` (4, 1..10), `rag_max_evidence`* (6), `chunk_size` (900), `chunk_overlap` (120), `policy_max_doc_bytes`* (200000) |
| Logging | `log_level` (INFO), `log_format` (`text`/`json`) |

Validation: medium < high threshold; overlap < chunk size; `ollama_base_url` must be http(s) on localhost/127.0.0.1/::1
unless `allow_remote_ollama`; Ollama model names ending in `-cloud` / containing `:cloud` are rejected ($0 policy).

## `fraudintel.errors`

`FraudIntelError(message="", *, code=None, context=None)` with `.message`, `.code`, `.context: dict`, and class attributes
`default_code` and `http_status`. Subclasses (status/code): `NotFoundError` 404 `not_found`, `ConflictError` 409 `conflict`,
`ValidationError` 422 `validation_error`, `ModelNotTrainedError` 503 `model_not_trained`, `IndexNotBuiltError` 503
`index_not_built`, `ProviderUnavailableError` 503 `provider_unavailable`, `ConfigurationError` 500, `StorageError` 500.
API mapping can use `exc.http_status` and `{"detail": exc.message, "code": exc.code}`. For the 409 on an existing active
investigation, put the id in `context={"investigation_id": ...}`.

## `fraudintel.logging_setup`

`configure_logging(settings=None, *, level=None, fmt=None, stream=None) -> logging.Handler` is idempotent and replaces its own
previous handler. `get_logger(name)`. Structured fields go through `extra={...}`. `RedactingFilter` masks the API key value anywhere it appears,
and masks extra keys containing `api_key`/`authorization`/`password`/`secret`/`token`.

## `fraudintel.domain.transaction` / `fraudintel.domain.scoring`

As in §4.1/§4.2. Additional public helpers:
- `TRANSACTION_ID_PATTERN`, `CUSTOMER_ID_PATTERN`, `MERCHANT_ID_PATTERN`, `DEVICE_ID_PATTERN` (regex strings for API path params), `SUPPORTED_CURRENCIES` (frozenset),
  `LABEL_FIELDS = ("is_fraud", "fraud_pattern")`, `Transaction.without_labels() -> dict` (JSON-mode dump without labels, for `TransactionOut`).
- `to_utc(dt)` and `format_timestamp(dt) -> str` (fixed-width `YYYY-MM-DDTHH:MM:SS.ffffff+00:00`, the canonical DB format).
- `risk_band_for(p, medium, high) -> RiskBand`.
- Transaction validation: ids match their regex, amount is `Decimal` > 0 and ≤ 1,000,000 with at most 2 dp (normalised to 2 dp, e.g. `"12.5"` becomes `12.50`),
  currency is uppercase and in the supported set, the timestamp must be tz-aware (normalised to UTC, at most now+5 min), country matches `^[A-Z]{2}$`.
  Blank-string labels become `None`. `extra="forbid"`.

## `fraudintel.storage`

```python
connect(db_path) -> sqlite3.Connection          # WAL, foreign_keys=ON, busy_timeout=5000, Row factory, check_same_thread=False
init_schema(conn) -> None                       # idempotent; PRAGMA user_version = SCHEMA_VERSION (1)
init_db(settings) -> Database                   # ensure_dirs + schema
class Database(path):  .connect(), .session() (ctx: commit/rollback/close), .init_schema(), Database.from_settings(s)
ConnectionSource = Database | sqlite3.Connection
```

Every repo constructor takes a `ConnectionSource`. A `Database` opens a short-lived connection per call, so it is safe to share across
threads (recommended for the API and background tasks). A caller-owned `Connection` is reused and not closed by the repo. Each write commits.

```python
class TransactionsRepo(source):
    upsert_many(txns) -> tuple[int, int]                     # (inserted, duplicates); INSERT OR IGNORE
    get(txn_id) -> Transaction | None
    exists(txn_id) -> bool
    history(customer_id, before: datetime, limit=500) -> list[Transaction]   # strictly before, most recent `limit`, ascending
    list(*, flagged=None, risk_band=None, limit=50, offset=0) -> list[tuple[Transaction, ScoreResult | None]]
        # latest score joined; sorted probability desc (unscored last), then timestamp desc; any filter excludes unscored
    count(*, flagged=None, risk_band=None) -> int            # same filter semantics as list (use for `total`)
    all(*, batch_size=2000) -> Iterator[Transaction]         # ascending (timestamp, transaction_id)
    ids() -> list[str]

class ScoresRepo(source):
    add(r: ScoreResult) -> None                 # NotFoundError if txn not ingested (FK)
    add_many(results) -> int                    # one transaction
    latest(txn_id) -> ScoreResult | None
    latest_many(txn_ids) -> dict[str, ScoreResult]
    history(txn_id, limit=50) -> list[ScoreResult]   # newest first
    count() -> int; count_scored_transactions() -> int

class InvestigationsRepo(source):
    save(inv: Investigation) -> None            # upsert by id; NotFoundError if txn not ingested (FK)
    get(inv_id) -> Investigation | None
    active_for_txn(txn_id) -> Investigation | None    # newest RUNNING/AWAITING_APPROVAL
    for_txn(txn_id) -> list[Investigation]
    list(status=None, limit=50, offset=0) -> list[Investigation]   # updated_at desc; status enum or str
    count(status=None) -> int
    mark_stale_running_failed(error="interrupted by restart") -> list[Investigation]   # no audit rows written
    append_audit(inv_id, txn_id, event, actor, details=None) -> int   # returns row id; details JSON (default=str)
    audit(inv_id=None, limit=200) -> list[AuditEntry]  # chronological; the most recent `limit`

@dataclass(frozen=True) class ChunkRow: chunk_id, source, title, section, text, content_hash="" (auto sha256 of text), embedding: np.ndarray | None = None
content_hash(text) -> str
class PolicyChunksRepo(source):
    replace_all(rows, embedder: str, dim: int) -> None   # atomic; float32 LE blobs; writes index_meta; ValidationError on bad dim/dup ids
    load_matrix() -> tuple[list[ChunkRow], np.ndarray | None, str | None]
        # rows WITHOUT embeddings (vectors are in matrix, row i <-> rows[i]); matrix None if empty or any row lacks a vector
    rows(*, with_embeddings=False) -> list[ChunkRow]; get(chunk_id) -> ChunkRow | None
    content_hashes() -> dict[str, str]; meta() -> dict  # embedder, dim:int, indexed_at, n_chunks:int ({} if never indexed)
    count() -> int; list_sources() -> list[{"source","title","n_chunks"}]; clear() -> None
```

## `fraudintel.cli`

`main(argv=None) -> int` handles `generate | ingest | train | retrain | score-all | index-policies`. Implementations are lazy-imported
per the §4.3/§4.4/§4.5 signatures. A missing module or function prints `error: '<cmd>' is not implemented yet` and exits **3**. Domain
errors exit 1, argparse errors exit 2. `index-policies [--rebuild]` calls `fraudintel.rag.indexer.index_policies(settings, rebuild=...)` after `init_db`.
`train` defaults to `promote_policy="always"` and `retrain` to `"if_better"` (override with `--promote`).

## `tests/conftest.py`

The following are autouse for every test: all `FRAUDINTEL_*` env vars are cleared, dotenv is disabled, every path points under `tmp_path/fi`,
`env=test`, `model_backend=sklearn`, `llm_provider=template`, `embedding_provider=hashing`, `api_key=test-key`, the real policy docs are
copied into the tmp `policies_dir`, the settings cache is reset, LangSmith/LangChain tracing vars are removed, and the **network guard** is on
(blocks non-loopback connects and loopback port 11434 with `BlockedNetworkError(ConnectionRefusedError)`, which surfaces as `httpx.ConnectError`).
Tests marked `@pytest.mark.ollama` are exempt from the guard.

Fixtures: `tmp_data_dir`, `tmp_settings`, `override_settings(**kw) -> Settings`, `reset_settings_cache`, `db` (initialised
`Database`), `db_conn`, `txn_repo`, `scores_repo`, `inv_repo`, `chunks_repo`, `make_transaction(**overrides)` (ids `TXN-00000001`.. and
`CUST-000001`, ts `2026-01-01T08:00Z + n min`), `make_score_result(txn_id, probability, **overrides)`, `ingested_transactions` (5 stored
txns), `small_dataset` / `trained_env` / `trained_registry` (session-scoped; **skip until T12 data/ML modules exist**; `trained_env`
has its own settings, so use `trained_env.settings` with it).

Tests are package-style (`tests/__init__.py`). **Other owners should add an `__init__.py` to their `tests/<dir>/`** so that test
module basenames cannot collide.

## Deviations from ARCHITECTURE §4 / §7

1. Repo constructors take `Database | sqlite3.Connection` (the architecture did not specify constructor arguments).
2. Additional optional keyword parameters and methods were added (all backward compatible): `TransactionsRepo.count(flagged=, risk_band=)`, `exists`, `ids`, `all(batch_size=)`;
   `ScoresRepo.add_many/latest_many/history/count*`; `InvestigationsRepo.for_txn/count/mark_stale_running_failed`; `append_audit` returns
   the row id (the architecture says `None`); `PolicyChunksRepo.rows/get/content_hashes/meta/count/clear`.
3. `InvestigationsRepo.audit` returns chronological order (ascending id) and keeps the most recent `limit` entries.
4. `ChunkRow` was not defined in the architecture. It is a frozen dataclass here (it holds a NumPy array), not a pydantic model.
5. Schema additions: indexes `ix_txn_ts`, `ix_scores_txn_id`, `ix_inv_txn`, `ix_audit_inv`, `ix_chunks_source`, and **triggers that abort
   UPDATE/DELETE on `audit_log`**, which enforce append-only in the DB as well as in the repo.
6. Settings: the extra fields marked * above, plus `prod` allowed for `env`. Error classes `ProviderUnavailableError`, `ConfigurationError`
   and `StorageError` were added. `llm.base.LLMUnavailableError` (eng-b) may subclass `ProviderUnavailableError`, but nothing requires it.
7. CLI "not implemented" uses exit code 3, which is distinct from domain errors (1).
