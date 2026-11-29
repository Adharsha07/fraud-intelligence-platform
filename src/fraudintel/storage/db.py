"""SQLite connection management and schema initialisation (ARCHITECTURE.md section 4.6).

Two ways to give a repository a database:

* a ``Database`` (path holder; every repo call opens a short-lived connection and closes it) -
  safe to share across threads (FastAPI thread pool, background tasks). Recommended default.
* a ``sqlite3.Connection`` from ``connect()`` - the repo reuses it (one connection per request /
  thread / batch job). The caller owns and closes it.

Both forms commit each repo write on success and roll back on error.

Journal mode: WAL is persistent in the database file, so it is set once by ``init_schema`` (every
entry point - CLI, API, indexer - initialises the schema before use). ``connect`` only applies the
per-connection pragmas (``busy_timeout``, ``foreign_keys``, ``synchronous``).

Cross-process invariant: at most one active (``running`` / ``awaiting_approval``) investigation per
transaction, enforced by the partial unique index ``ux_investigations_active_txn`` (the CLI and the
API are separate processes, so an in-process lock alone is not enough).
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeAlias

from fraudintel.domain.investigation import AuditEvent, Investigation, InvestigationStatus
from fraudintel.domain.transaction import format_timestamp

if TYPE_CHECKING:
    from fraudintel.config import Settings

__all__ = [
    "ACTIVE_INVESTIGATION_INDEX",
    "SCHEMA_VERSION",
    "SUPERSEDED_DUPLICATE_ERROR",
    "ConnectionSource",
    "Database",
    "connect",
    "init_db",
    "init_schema",
    "schema_sql",
    "table_names",
]

log = logging.getLogger(__name__)

SCHEMA_VERSION = 2
"""1: initial schema. 2: partial unique index ``ux_investigations_active_txn``."""
BUSY_TIMEOUT_MS = 5000

ACTIVE_INVESTIGATION_INDEX = "ux_investigations_active_txn"
SUPERSEDED_DUPLICATE_ERROR = "superseded duplicate active investigation"
_ACTIVE_INDEX_STATUSES = ("running", "awaiting_approval")
"""Must equal ``domain.investigation.ACTIVE_STATUSES`` (asserted by tests). Literal SQL: a partial
index ``WHERE`` clause cannot use bound parameters."""
_CREATE_ACTIVE_INDEX_SQL = (
    f"CREATE UNIQUE INDEX IF NOT EXISTS {ACTIVE_INVESTIGATION_INDEX} ON investigations(transaction_id) "
    "WHERE status IN ('running', 'awaiting_approval')"
)


def connect(db_path: Path | str) -> sqlite3.Connection:
    """Open a connection with ``foreign_keys=ON``, ``busy_timeout=5000`` and ``sqlite3.Row`` rows.

    WAL journal mode is persistent and set once by ``init_schema``. Creates the parent directory.
    ``check_same_thread=False`` - but do not share one connection between threads concurrently;
    use a ``Database`` or one connection per thread instead.
    """
    path = Path(db_path)
    in_memory = str(path) == ":memory:"
    if not in_memory:
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=BUSY_TIMEOUT_MS / 1000)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys = ON")
    if not in_memory:
        conn.execute("PRAGMA synchronous = NORMAL")  # per-connection; safe with WAL
    return conn


def schema_sql() -> str:
    """Contents of the packaged ``schema.sql``."""
    return resources.files("fraudintel.storage").joinpath("schema.sql").read_text(encoding="utf-8")


def init_schema(conn: sqlite3.Connection) -> None:
    """Create all tables/indexes/triggers if missing, enable WAL, apply migrations and record
    ``PRAGMA user_version``. Idempotent and safe to run concurrently from several processes.

    Commits any transaction already open on ``conn`` (``executescript`` semantics).
    """
    conn.executescript(schema_sql())
    _enable_wal(conn)
    _ensure_active_investigation_index(conn)
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    if current < SCHEMA_VERSION:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()


def _enable_wal(conn: sqlite3.Connection) -> None:
    """Switch a file-backed database to WAL (persistent; a no-op once set). In-memory and temporary
    databases keep their journal mode ("memory"/"delete") - SQLite ignores WAL for them."""
    file_name = next((row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main"), "")
    if not file_name:
        return
    mode = str(conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]).lower()
    if mode != "wal":
        log.warning("could not enable WAL journal mode", extra={"journal_mode": mode})


def _index_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (name,)).fetchone()
    return row is not None


def _ensure_active_investigation_index(conn: sqlite3.Connection) -> None:
    """Migration 2: create ``ux_investigations_active_txn``.

    A database written before the index existed may already hold several active investigations
    for one transaction, which would make ``CREATE UNIQUE INDEX`` fail. Within one ``BEGIN
    IMMEDIATE`` transaction (so a concurrent process cannot slip a new duplicate in), every
    duplicate except the most recently updated one is marked ``failed`` with
    ``SUPERSEDED_DUPLICATE_ERROR`` (and an ``investigation_failed`` audit entry), then the index is
    created.
    """
    if _index_exists(conn, ACTIVE_INVESTIGATION_INDEX):
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        if _index_exists(conn, ACTIVE_INVESTIGATION_INDEX):  # another process won the race
            conn.commit()
            return
        superseded = _supersede_duplicate_active(conn)
        conn.execute(_CREATE_ACTIVE_INDEX_SQL)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    if superseded:
        log.warning(
            "marked duplicate active investigations failed before creating the unique index",
            extra={
                "index": ACTIVE_INVESTIGATION_INDEX,
                "count": len(superseded),
                "investigation_ids": superseded,
            },
        )


def _supersede_duplicate_active(conn: sqlite3.Connection) -> list[str]:
    """Mark all but the most recently updated active investigation of each transaction ``failed``.
    Returns the ids that were changed. Caller owns the transaction."""
    marks = ", ".join("?" * len(_ACTIVE_INDEX_STATUSES))
    rows = conn.execute(
        "SELECT investigation_id, transaction_id, payload_json FROM investigations "  # noqa: S608
        f"WHERE status IN ({marks}) "
        "ORDER BY transaction_id, updated_at DESC, created_at DESC, investigation_id DESC",
        _ACTIVE_INDEX_STATUSES,
    ).fetchall()
    now = datetime.now(UTC)
    now_text = format_timestamp(now)
    kept: dict[str, str] = {}
    superseded: list[str] = []
    for inv_id, txn_id, payload_json in ((r[0], r[1], r[2]) for r in rows):
        if txn_id not in kept:
            kept[txn_id] = inv_id
            continue
        conn.execute(
            "UPDATE investigations SET status = ?, payload_json = ?, updated_at = ? WHERE investigation_id = ?",
            (InvestigationStatus.FAILED.value, _failed_payload(payload_json, now), now_text, inv_id),
        )
        details = {"error": SUPERSEDED_DUPLICATE_ERROR, "kept_investigation_id": kept[txn_id]}
        conn.execute(
            "INSERT INTO audit_log (investigation_id, transaction_id, event, actor, details_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                inv_id,
                txn_id,
                AuditEvent.INVESTIGATION_FAILED.value,
                "system",
                json.dumps(details, sort_keys=True),
                now_text,
            ),
        )
        superseded.append(inv_id)
    return superseded


def _failed_payload(payload_json: str, now: datetime) -> str:
    """``payload_json`` rewritten as FAILED with the superseded error. Falls back to a raw JSON
    patch if the snapshot does not validate (a migration must not block startup)."""
    update: dict[str, Any] = {
        "status": InvestigationStatus.FAILED,
        "error": SUPERSEDED_DUPLICATE_ERROR,
        "updated_at": now,
    }
    try:
        inv = Investigation.model_validate_json(payload_json)
        return Investigation.model_validate({**inv.model_dump(), **update}).model_dump_json()
    except ValueError:  # pydantic.ValidationError is a ValueError
        try:
            raw = json.loads(payload_json)
        except ValueError:
            return payload_json
        if not isinstance(raw, dict):
            return payload_json
        raw.update(status=InvestigationStatus.FAILED.value, error=SUPERSEDED_DUPLICATE_ERROR)
        raw["updated_at"] = now.isoformat().replace("+00:00", "Z")
        return json.dumps(raw)


def table_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {r[0] for r in rows}


class Database:
    """Path holder that hands out fresh, configured connections. Thread-safe to share."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    @classmethod
    def from_settings(cls, settings: Settings) -> Database:
        return cls(settings.db_path)

    def connect(self) -> sqlite3.Connection:
        """New connection (caller closes it)."""
        return connect(self.path)

    @contextmanager
    def session(self) -> Iterator[sqlite3.Connection]:
        """``with db.session() as conn:`` - commits on success, rolls back on error, always closes."""
        with closing(self.connect()) as conn, conn:
            yield conn

    def init_schema(self) -> Database:
        with closing(self.connect()) as conn:
            init_schema(conn)
        return self

    def __repr__(self) -> str:
        return f"Database({str(self.path)!r})"


ConnectionSource: TypeAlias = Database | sqlite3.Connection
"""What repository constructors accept."""


def init_db(settings: Settings) -> Database:
    """Create directories, initialise the schema at ``settings.db_path`` and return a ``Database``."""
    settings.ensure_dirs()
    return Database.from_settings(settings).init_schema()


@contextmanager
def use_connection(source: ConnectionSource) -> Iterator[sqlite3.Connection]:
    """Yield a connection inside a transaction (commit on success / rollback on error).

    For a ``Database`` the connection is closed afterwards; a caller-provided connection is not.
    """
    if isinstance(source, sqlite3.Connection):
        with source:
            yield source
    else:
        with source.session() as conn:
            yield conn
