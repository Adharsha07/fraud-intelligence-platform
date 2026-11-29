"""Investigations read model + append-only audit log (``investigations`` / ``audit_log`` tables).

Security: ``# noqa: S608`` lines build SQL only from module constants and ``?`` placeholders;
every value is a bound parameter (ARCHITECTURE.md section 7.4).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from fraudintel.domain.investigation import (
    ACTIVE_STATUSES,
    AuditEntry,
    Investigation,
    InvestigationStatus,
)
from fraudintel.domain.transaction import format_timestamp
from fraudintel.errors import ConflictError, NotFoundError
from fraudintel.storage.db import ConnectionSource, use_connection

__all__ = ["InvestigationsRepo"]

_ACTIVE = tuple(sorted(s.value for s in ACTIVE_STATUSES))
_ACTIVE_UNIQUE_VIOLATION = "UNIQUE constraint failed: investigations.transaction_id"
"""SQLite message when ``ux_investigations_active_txn`` (storage/db.py) rejects a write."""


def _status_value(status: InvestigationStatus | str | None) -> str | None:
    return None if status is None else InvestigationStatus(status).value


def _is_active_unique_violation(exc: sqlite3.IntegrityError) -> bool:
    return _ACTIVE_UNIQUE_VIOLATION in str(exc)


class InvestigationsRepo:
    """Persists full ``Investigation`` snapshots (``payload_json``) and audit entries.

    The audit log is append-only: there is no update/delete method, and DB triggers abort any
    UPDATE/DELETE on ``audit_log``.
    """

    def __init__(self, source: ConnectionSource) -> None:
        self._source = source

    # ------------------------------------------------------------------ investigations
    def save(self, inv: Investigation) -> None:
        """Insert or update (by ``investigation_id``) the snapshot. ``transaction_id`` and
        ``created_at`` are immutable after the first insert. Raises ``NotFoundError`` if the
        transaction is not ingested (FK) and ``ConflictError`` if the write would leave two active
        (running / awaiting_approval) investigations for one transaction - enforced by the DB, so
        it holds across processes. ``ConflictError.context`` has ``transaction_id`` and, when it
        can be read, the existing active ``investigation_id``."""
        sql = (
            "INSERT INTO investigations (investigation_id, transaction_id, status, payload_json, report_path, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(investigation_id) DO UPDATE SET status = excluded.status, "
            "payload_json = excluded.payload_json, report_path = excluded.report_path, "
            "updated_at = excluded.updated_at"
        )
        params = (
            inv.investigation_id,
            inv.transaction_id,
            inv.status.value,
            inv.model_dump_json(),
            inv.report_path,
            format_timestamp(inv.created_at),
            format_timestamp(inv.updated_at),
        )
        try:
            with use_connection(self._source) as conn:
                conn.execute(sql, params)
        except sqlite3.IntegrityError as exc:
            if _is_active_unique_violation(exc):
                raise self._active_conflict(inv) from exc
            raise NotFoundError(f"transaction {inv.transaction_id} not found") from exc

    def _active_conflict(self, inv: Investigation) -> ConflictError:
        context: dict[str, Any] = {"transaction_id": inv.transaction_id}
        try:
            existing = self.active_for_txn(inv.transaction_id)
        except (sqlite3.Error, ValueError):  # best effort: the conflict itself is what matters
            existing = None
        if existing is not None and existing.investigation_id != inv.investigation_id:
            context["investigation_id"] = existing.investigation_id
            message = (
                f"An active investigation already exists for {inv.transaction_id}: "
                f"{existing.investigation_id} (status {existing.status.value})"
            )
        else:
            message = f"An active investigation already exists for {inv.transaction_id}"
        return ConflictError(message, context=context)

    def get(self, inv_id: str) -> Investigation | None:
        with use_connection(self._source) as conn:
            row = conn.execute(
                "SELECT payload_json FROM investigations WHERE investigation_id = ?", (inv_id,)
            ).fetchone()
        return Investigation.model_validate_json(row[0]) if row else None

    def active_for_txn(self, txn_id: str) -> Investigation | None:
        """Most recently created RUNNING / AWAITING_APPROVAL investigation for the transaction."""
        marks = ", ".join("?" * len(_ACTIVE))
        with use_connection(self._source) as conn:
            row = conn.execute(
                f"SELECT payload_json FROM investigations WHERE transaction_id = ? AND status IN ({marks}) "  # noqa: S608
                "ORDER BY created_at DESC, investigation_id DESC LIMIT 1",
                (txn_id, *_ACTIVE),
            ).fetchone()
        return Investigation.model_validate_json(row[0]) if row else None

    def for_txn(self, txn_id: str) -> list[Investigation]:
        """All investigations of a transaction, newest first."""
        with use_connection(self._source) as conn:
            rows = conn.execute(
                "SELECT payload_json FROM investigations WHERE transaction_id = ? "
                "ORDER BY created_at DESC, investigation_id DESC",
                (txn_id,),
            ).fetchall()
        return [Investigation.model_validate_json(r[0]) for r in rows]

    def list(
        self, status: InvestigationStatus | str | None = None, limit: int = 50, offset: int = 0
    ) -> list[Investigation]:
        """Newest-updated first, optionally filtered by status."""
        status_value = _status_value(status)
        where, params = ("WHERE status = ? ", [status_value]) if status_value else ("", [])
        with use_connection(self._source) as conn:
            rows = conn.execute(
                f"SELECT payload_json FROM investigations {where}"  # noqa: S608
                "ORDER BY updated_at DESC, investigation_id DESC LIMIT ? OFFSET ?",
                (*params, max(0, limit), max(0, offset)),
            ).fetchall()
        return [Investigation.model_validate_json(r[0]) for r in rows]

    def count(self, status: InvestigationStatus | str | None = None) -> int:
        status_value = _status_value(status)
        with use_connection(self._source) as conn:
            if status_value:
                row = conn.execute(
                    "SELECT COUNT(*) FROM investigations WHERE status = ?", (status_value,)
                ).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) FROM investigations").fetchone()
        return int(row[0])

    def mark_stale_running_failed(self, error: str = "interrupted by restart") -> list[Investigation]:
        """Restart safety (section 6.4): mark every RUNNING investigation FAILED with ``error`` and
        return the updated snapshots. Does not write audit entries (the caller decides)."""
        updated: list[Investigation] = []
        now = datetime.now(UTC)
        for inv in self.list(InvestigationStatus.RUNNING, limit=1_000_000):
            failed = Investigation.model_validate(
                {
                    **inv.model_dump(),
                    "status": InvestigationStatus.FAILED,
                    "error": error,
                    "updated_at": now,
                }
            )
            self.save(failed)
            updated.append(failed)
        return updated

    # ------------------------------------------------------------------ audit log
    def append_audit(
        self,
        inv_id: str,
        txn_id: str,
        event: str,
        actor: str,
        details: Mapping[str, Any] | None = None,
    ) -> int:
        """Append one audit entry; returns its id. ``event``: an ``AuditEvent`` value (str enums ok).
        ``details`` must be JSON-serialisable (non-JSON values are stringified). Never put secrets here."""
        details_json = json.dumps(dict(details or {}), default=str, sort_keys=True, ensure_ascii=False)
        with use_connection(self._source) as conn:
            cur = conn.execute(
                "INSERT INTO audit_log (investigation_id, transaction_id, event, actor, details_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (inv_id, txn_id, str(event), actor, details_json, format_timestamp(datetime.now(UTC))),
            )
            return int(cur.lastrowid or 0)

    def audit(self, inv_id: str | None = None, limit: int = 200) -> list[AuditEntry]:
        """Audit entries in chronological order (ascending id). With more than ``limit`` matching
        entries, the most recent ``limit`` are returned. ``inv_id=None`` means all investigations."""
        where, params = ("WHERE investigation_id = ? ", [inv_id]) if inv_id is not None else ("", [])
        with use_connection(self._source) as conn:
            rows = conn.execute(
                "SELECT id, investigation_id, transaction_id, event, actor, details_json, created_at "  # noqa: S608
                f"FROM audit_log {where}ORDER BY id DESC LIMIT ?",
                (*params, max(0, limit)),
            ).fetchall()
        return [
            AuditEntry(
                id=r[0],
                investigation_id=r[1],
                transaction_id=r[2],
                event=r[3],
                actor=r[4],
                details=json.loads(r[5]),
                created_at=datetime.fromisoformat(r[6]),
            )
            for r in reversed(rows)
        ]
