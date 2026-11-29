from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from fraudintel.domain.investigation import (
    ACTIVE_STATUSES,
    AuditEvent,
    Investigation,
    InvestigationStatus,
    new_investigation_id,
)
from fraudintel.errors import ConflictError
from fraudintel.storage import db as db_module
from fraudintel.storage.db import (
    ACTIVE_INVESTIGATION_INDEX,
    SCHEMA_VERSION,
    SUPERSEDED_DUPLICATE_ERROR,
    Database,
    connect,
    init_db,
    init_schema,
    schema_sql,
    table_names,
)
from fraudintel.storage.investigations_repo import InvestigationsRepo
from fraudintel.storage.transactions_repo import TransactionsRepo

EXPECTED_TABLES = {"transactions", "scores", "investigations", "audit_log", "policy_chunks", "index_meta"}


def _index_sql(conn: sqlite3.Connection) -> str | None:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = ?", (ACTIVE_INVESTIGATION_INDEX,)
    ).fetchone()
    return None if row is None else row[0]


def test_init_schema_creates_all_tables(db: Database) -> None:
    with db.session() as conn:
        assert table_names(conn) >= EXPECTED_TABLES
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        sql = _index_sql(conn)
    assert sql is not None and "UNIQUE" in sql and "WHERE status IN" in sql


def test_active_index_statuses_match_domain() -> None:
    assert set(db_module._ACTIVE_INDEX_STATUSES) == {s.value for s in ACTIVE_STATUSES}
    for status in ACTIVE_STATUSES:
        assert f"'{status.value}'" in db_module._CREATE_ACTIVE_INDEX_SQL
    finished = set(InvestigationStatus) - set(ACTIVE_STATUSES)
    for status in finished:
        assert f"'{status.value}'" not in db_module._CREATE_ACTIVE_INDEX_SQL


def test_init_schema_is_idempotent(db: Database, make_transaction) -> None:
    from fraudintel.storage.transactions_repo import TransactionsRepo

    TransactionsRepo(db).upsert_many([make_transaction()])
    conn = connect(db.path)
    try:
        init_schema(conn)
        init_schema(conn)
    finally:
        conn.close()
    db.init_schema()
    assert TransactionsRepo(db).count() == 1  # data survives re-init


def test_connection_pragmas(db: Database) -> None:
    conn = connect(db.path)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert conn.row_factory is sqlite3.Row
    finally:
        conn.close()


def test_wal_is_set_once_by_init_not_per_connection(tmp_path: Path) -> None:
    path = tmp_path / "fresh.db"
    conn = connect(path)  # plain connect no longer switches the journal mode
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
        init_schema(conn)
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    finally:
        conn.close()
    # persistent in the file: a brand-new connection (and a raw sqlite3 one) sees WAL
    again = connect(path)
    raw = sqlite3.connect(path)
    try:
        assert again.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert raw.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert again.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        again.close()
        raw.close()


def test_in_memory_database_still_works() -> None:
    conn = connect(":memory:")
    try:
        init_schema(conn)
        init_schema(conn)
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "memory"
        assert table_names(conn) >= EXPECTED_TABLES
        assert _index_sql(conn) is not None
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        conn.close()


# ----------------------------------------------------------------------------- migration 2 (R7)


def _legacy_db(path: Path) -> sqlite3.Connection:
    """A schema-version-1 database: tables from schema.sql but no active-investigation index."""
    conn = connect(path)
    conn.executescript(schema_sql())
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    assert _index_sql(conn) is None
    return conn


def _active(txn_id: str, status: InvestigationStatus, updated: datetime, created: datetime) -> Investigation:
    return Investigation(
        investigation_id=new_investigation_id(),
        transaction_id=txn_id,
        status=status,
        created_at=created,
        updated_at=updated,
    )


def test_migration_repairs_existing_duplicate_active_investigations(
    tmp_path: Path, make_transaction, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "legacy.db"
    conn = _legacy_db(path)
    t0 = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
    txn_a, txn_b, txn_c = (make_transaction() for _ in range(3))
    try:
        TransactionsRepo(conn).upsert_many([txn_a, txn_b, txn_c])
        repo = InvestigationsRepo(conn)
        # txn_a: three active rows; the most recently *updated* one (created first) must survive
        a_old = _active(txn_a.transaction_id, InvestigationStatus.RUNNING, t0, t0)
        a_newest = _active(
            txn_a.transaction_id, InvestigationStatus.AWAITING_APPROVAL, t0 + timedelta(hours=2), t0
        )
        a_mid = _active(
            txn_a.transaction_id,
            InvestigationStatus.RUNNING,
            t0 + timedelta(hours=1),
            t0 + timedelta(minutes=30),
        )
        # txn_b: one active + one finished -> untouched; txn_c: two running
        b_active = _active(txn_b.transaction_id, InvestigationStatus.RUNNING, t0, t0)
        b_failed = _active(txn_b.transaction_id, InvestigationStatus.FAILED, t0, t0)
        c_old = _active(txn_c.transaction_id, InvestigationStatus.RUNNING, t0, t0)
        c_new = _active(txn_c.transaction_id, InvestigationStatus.RUNNING, t0 + timedelta(seconds=1), t0)
        for inv in (a_old, a_newest, a_mid, b_active, b_failed, c_old, c_new):
            repo.save(inv)  # legacy DB: duplicates are accepted
        assert len([i for i in repo.for_txn(txn_a.transaction_id) if i.is_active]) == 3

        caplog.set_level(logging.WARNING, logger="fraudintel.storage.db")
        init_schema(conn)

        assert _index_sql(conn) is not None
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert repo.active_for_txn(txn_a.transaction_id) == a_newest
        assert repo.active_for_txn(txn_b.transaction_id) == b_active
        assert repo.active_for_txn(txn_c.transaction_id) == c_new
        superseded = {a_old.investigation_id, a_mid.investigation_id, c_old.investigation_id}
        for inv_id in superseded:
            inv = repo.get(inv_id)
            assert inv is not None
            assert inv.status is InvestigationStatus.FAILED
            assert inv.error == SUPERSEDED_DUPLICATE_ERROR
            row = conn.execute(
                "SELECT status, updated_at FROM investigations WHERE investigation_id = ?", (inv_id,)
            ).fetchone()
            assert row[0] == "failed" and row[1] > "2026-03-02"  # column kept in sync with payload
        assert repo.get(b_failed.investigation_id) == b_failed
        # every repair is audited
        audited = {e.investigation_id: e for e in repo.audit() if e.event == AuditEvent.INVESTIGATION_FAILED}
        assert set(audited) == superseded
        assert audited[a_old.investigation_id].details == {
            "error": SUPERSEDED_DUPLICATE_ERROR,
            "kept_investigation_id": a_newest.investigation_id,
        }
        assert audited[c_old.investigation_id].actor == "system"
        # one warning naming the changed ids
        warnings = [r for r in caplog.records if r.name == "fraudintel.storage.db"]
        assert len(warnings) == 1 and warnings[0].levelno == logging.WARNING
        assert sorted(warnings[0].investigation_ids) == sorted(superseded)
        # and from now on the index enforces the invariant
        with pytest.raises(ConflictError):
            repo.save(_active(txn_b.transaction_id, InvestigationStatus.RUNNING, t0, t0))
    finally:
        conn.close()


def test_migration_on_legacy_db_without_duplicates_changes_nothing(
    tmp_path: Path, make_transaction, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "legacy-clean.db"
    conn = _legacy_db(path)
    try:
        txn = make_transaction()
        TransactionsRepo(conn).upsert_many([txn])
        t0 = datetime(2026, 3, 1, tzinfo=UTC)
        inv = _active(txn.transaction_id, InvestigationStatus.AWAITING_APPROVAL, t0, t0)
        InvestigationsRepo(conn).save(inv)
        caplog.set_level(logging.WARNING, logger="fraudintel.storage.db")
        init_schema(conn)
        assert InvestigationsRepo(conn).get(inv.investigation_id) == inv
        assert InvestigationsRepo(conn).audit() == []
        assert not [r for r in caplog.records if r.name == "fraudintel.storage.db"]
        assert _index_sql(conn) is not None
    finally:
        conn.close()


def test_migration_repairs_unparseable_payload_without_blocking(tmp_path: Path, make_transaction) -> None:
    conn = _legacy_db(tmp_path / "legacy-bad.db")
    try:
        txn = make_transaction()
        TransactionsRepo(conn).upsert_many([txn])
        t0 = datetime(2026, 3, 1, tzinfo=UTC)
        keep = _active(txn.transaction_id, InvestigationStatus.RUNNING, t0 + timedelta(minutes=1), t0)
        InvestigationsRepo(conn).save(keep)
        with conn:
            conn.execute(
                "INSERT INTO investigations (investigation_id, transaction_id, status, payload_json, "
                "created_at, updated_at) VALUES ('INV-0000000000ff', ?, 'running', '{\"status\": \"running\"}', "
                "'2026-03-01T00:00:00.000000+00:00', '2026-03-01T00:00:00.000000+00:00')",
                (txn.transaction_id,),
            )
        init_schema(conn)
        row = conn.execute(
            "SELECT status, payload_json FROM investigations WHERE investigation_id = 'INV-0000000000ff'"
        ).fetchone()
        assert row[0] == "failed"
        assert SUPERSEDED_DUPLICATE_ERROR in row[1] and '"failed"' in row[1]
        assert InvestigationsRepo(conn).active_for_txn(txn.transaction_id) == keep
    finally:
        conn.close()


def test_init_is_idempotent_with_index_and_data(db: Database, ingested_transactions) -> None:
    repo = InvestigationsRepo(db)
    t0 = datetime(2026, 3, 1, tzinfo=UTC)
    active = _active(ingested_transactions[0].transaction_id, InvestigationStatus.RUNNING, t0, t0)
    repo.save(active)
    for _ in range(2):
        db.init_schema()
        init_db_conn = connect(db.path)
        try:
            init_schema(init_db_conn)
        finally:
            init_db_conn.close()
    with db.session() as conn:
        names = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name = ?",
                (ACTIVE_INVESTIGATION_INDEX,),
            )
        ]
        assert names == [ACTIVE_INVESTIGATION_INDEX]
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert repo.get(active.investigation_id) == active
    assert repo.audit() == []
    with pytest.raises(ConflictError):
        repo.save(_active(active.transaction_id, InvestigationStatus.RUNNING, t0, t0))


def test_init_schema_leaves_no_open_transaction(tmp_path: Path) -> None:
    conn = _legacy_db(tmp_path / "tx.db")
    try:
        init_schema(conn)
        assert not conn.in_transaction
    finally:
        conn.close()


def test_init_db_uses_tmp_paths_only(tmp_settings, tmp_data_dir) -> None:
    database = init_db(tmp_settings)
    assert database.path == tmp_settings.db_path
    assert database.path.is_file()
    assert tmp_data_dir in database.path.parents
    assert tmp_settings.models_dir.is_dir() and tmp_settings.reports_dir.is_dir()


def test_session_rolls_back_on_error(db: Database) -> None:
    with pytest.raises(RuntimeError), db.session() as conn:
        conn.execute("INSERT INTO index_meta (key, value) VALUES ('k', 'v')")
        raise RuntimeError("boom")
    with db.session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM index_meta").fetchone()[0] == 0


def test_foreign_keys_enforced(db: Database) -> None:
    with pytest.raises(sqlite3.IntegrityError), db.session() as conn:
        conn.execute(
            "INSERT INTO scores (transaction_id, model_version, probability, risk_band, flagged, result_json, "
            "scored_at) VALUES ('TXN-99999999', 'v1', 0.5, 'medium', 1, '{}', 'x')"
        )
