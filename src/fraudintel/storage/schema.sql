-- fraudintel application schema (ARCHITECTURE.md section 4.6). Idempotent: safe to run repeatedly.
-- Timestamps are canonical fixed-width ISO-8601 UTC strings (domain.transaction.format_timestamp),
-- so lexicographic order == chronological order.
-- LangGraph checkpoints live in a separate database (checkpoint_db_path) managed by SqliteSaver.

CREATE TABLE IF NOT EXISTS transactions (
  transaction_id    TEXT PRIMARY KEY,
  customer_id       TEXT NOT NULL,
  merchant_id       TEXT NOT NULL,
  merchant_category TEXT NOT NULL,
  amount            TEXT NOT NULL,             -- Decimal string, 2 dp
  currency          TEXT NOT NULL,
  timestamp         TEXT NOT NULL,             -- ISO-8601 UTC
  channel           TEXT NOT NULL,
  device_id         TEXT NOT NULL,
  country           TEXT NOT NULL,
  latitude          REAL NOT NULL,
  longitude         REAL NOT NULL,
  is_fraud          INTEGER,                   -- synthetic ground truth (0/1/NULL); never a feature
  fraud_pattern     TEXT,                      -- synthetic ground truth; never a feature
  ingested_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_txn_customer_ts ON transactions(customer_id, timestamp);
CREATE INDEX IF NOT EXISTS ix_txn_ts ON transactions(timestamp, transaction_id);

CREATE TABLE IF NOT EXISTS scores (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  transaction_id TEXT NOT NULL REFERENCES transactions(transaction_id),
  model_version  TEXT NOT NULL,
  probability    REAL NOT NULL,
  risk_band      TEXT NOT NULL,
  flagged        INTEGER NOT NULL,
  result_json    TEXT NOT NULL,                -- full ScoreResult
  scored_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_scores_txn ON scores(transaction_id, scored_at);
CREATE INDEX IF NOT EXISTS ix_scores_txn_id ON scores(transaction_id, id);
CREATE INDEX IF NOT EXISTS ix_scores_flagged ON scores(flagged, probability);
-- "latest score" = MAX(id) per transaction_id

CREATE TABLE IF NOT EXISTS investigations (
  investigation_id TEXT PRIMARY KEY,
  transaction_id   TEXT NOT NULL REFERENCES transactions(transaction_id),
  status           TEXT NOT NULL,
  payload_json     TEXT NOT NULL,              -- full Investigation model snapshot
  report_path      TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_inv_status ON investigations(status, updated_at);
CREATE INDEX IF NOT EXISTS ix_inv_txn ON investigations(transaction_id, status);
-- At most one active investigation per transaction (cross-process): the partial unique index
--   ux_investigations_active_txn ON investigations(transaction_id)
--   WHERE status IN ('running','awaiting_approval')
-- is created by storage/db.py init_schema (migration 2), which first marks pre-existing duplicate
-- active rows 'failed' - a plain CREATE here would abort the whole script on such a database.

-- Append-only business audit trail. The repo exposes no UPDATE/DELETE and triggers enforce it.
CREATE TABLE IF NOT EXISTS audit_log (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  investigation_id TEXT NOT NULL,
  transaction_id   TEXT NOT NULL,
  event            TEXT NOT NULL,  -- investigation_started | awaiting_approval | decision_recorded | report_generated | investigation_failed
  actor            TEXT NOT NULL,  -- "system" | analyst name
  details_json     TEXT NOT NULL,
  created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_audit_inv ON audit_log(investigation_id, id);
CREATE TRIGGER IF NOT EXISTS trg_audit_no_update BEFORE UPDATE ON audit_log
BEGIN
  SELECT RAISE(ABORT, 'audit_log is append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_audit_no_delete BEFORE DELETE ON audit_log
BEGIN
  SELECT RAISE(ABORT, 'audit_log is append-only');
END;

CREATE TABLE IF NOT EXISTS policy_chunks (
  chunk_id     TEXT PRIMARY KEY,
  source       TEXT NOT NULL,
  title        TEXT NOT NULL,
  section      TEXT NOT NULL,
  text         TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  embedding    BLOB,                           -- float32 little-endian, L2-normalised; NULL = lexical-only
  embedder     TEXT NOT NULL,
  dim          INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_chunks_source ON policy_chunks(source);

CREATE TABLE IF NOT EXISTS index_meta (
  key   TEXT PRIMARY KEY,                      -- embedder, dim, indexed_at, n_chunks
  value TEXT NOT NULL
);
