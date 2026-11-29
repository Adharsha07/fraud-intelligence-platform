"""Transactions repository (``transactions`` table; latest score joined from ``scores``).

Security: ``# noqa: S608`` lines build SQL only from module constants and ``?`` placeholders;
every value is a bound parameter (ARCHITECTURE.md section 7.4).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from fraudintel.domain.scoring import RiskBand, ScoreResult
from fraudintel.domain.transaction import Transaction, format_timestamp
from fraudintel.storage.db import ConnectionSource, use_connection

__all__ = ["TransactionsRepo"]

_COLUMNS = (
    "transaction_id",
    "customer_id",
    "merchant_id",
    "merchant_category",
    "amount",
    "currency",
    "timestamp",
    "channel",
    "device_id",
    "country",
    "latitude",
    "longitude",
    "is_fraud",
    "fraud_pattern",
)
_COLS_SQL = ", ".join(f"t.{c}" for c in _COLUMNS)
_SELECT = f"SELECT {_COLS_SQL} FROM transactions t"  # noqa: S608
_LATEST_SCORE_JOIN = (
    " LEFT JOIN scores s ON s.id = "
    "(SELECT MAX(s2.id) FROM scores s2 WHERE s2.transaction_id = t.transaction_id)"
)


def _to_row(txn: Transaction, ingested_at: str) -> tuple[Any, ...]:
    return (
        txn.transaction_id,
        txn.customer_id,
        txn.merchant_id,
        txn.merchant_category.value,
        str(txn.amount),
        txn.currency,
        format_timestamp(txn.timestamp),
        txn.channel.value,
        txn.device_id,
        txn.country,
        float(txn.latitude),
        float(txn.longitude),
        None if txn.is_fraud is None else int(txn.is_fraud),
        None if txn.fraud_pattern is None else txn.fraud_pattern.value,
        ingested_at,
    )


def _from_row(row: sqlite3.Row | Sequence[Any]) -> Transaction:
    data = {c: row[i] for i, c in enumerate(_COLUMNS)}
    data["amount"] = Decimal(data["amount"])
    data["timestamp"] = datetime.fromisoformat(data["timestamp"])
    if data["is_fraud"] is not None:
        data["is_fraud"] = bool(data["is_fraud"])
    return Transaction.model_validate(data)


def _score_filters(flagged: bool | None, risk_band: RiskBand | str | None) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if flagged is not None:
        clauses.append("s.flagged = ?")
        params.append(int(flagged))
    if risk_band is not None:
        clauses.append("s.risk_band = ?")
        params.append(RiskBand(risk_band).value)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


class TransactionsRepo:
    """CRUD for transactions. Ground-truth labels are stored; callers decide what to expose."""

    def __init__(self, source: ConnectionSource) -> None:
        self._source = source

    @property
    def source(self) -> ConnectionSource:
        """The ``Database`` / connection this repo uses (lets callers build sibling repos)."""
        return self._source

    def upsert_many(self, txns: Sequence[Transaction]) -> tuple[int, int]:
        """``INSERT OR IGNORE`` (idempotent re-ingestion). Returns ``(inserted, duplicates)``.

        Duplicates are rows whose ``transaction_id`` already exists (or repeats within ``txns``).
        """
        if not txns:
            return 0, 0
        now = format_timestamp(datetime.now(UTC))
        rows = [_to_row(t, now) for t in txns]
        placeholders = ", ".join("?" * (len(_COLUMNS) + 1))
        sql = (
            f"INSERT OR IGNORE INTO transactions ({', '.join(_COLUMNS)}, ingested_at) VALUES ({placeholders})"  # noqa: S608
        )
        with use_connection(self._source) as conn:
            before = conn.total_changes
            conn.executemany(sql, rows)
            inserted = conn.total_changes - before
        return inserted, len(rows) - inserted

    def get(self, transaction_id: str) -> Transaction | None:
        with use_connection(self._source) as conn:
            row = conn.execute(f"{_SELECT} WHERE t.transaction_id = ?", (transaction_id,)).fetchone()
        return _from_row(row) if row else None

    def exists(self, transaction_id: str) -> bool:
        with use_connection(self._source) as conn:
            row = conn.execute(
                "SELECT 1 FROM transactions WHERE transaction_id = ?", (transaction_id,)
            ).fetchone()
        return row is not None

    def history(self, customer_id: str, before: datetime, limit: int = 500) -> list[Transaction]:
        """The customer's most recent ``limit`` transactions strictly before ``before``, ascending
        by ``(timestamp, transaction_id)``. Naive ``before`` is treated as UTC."""
        if limit <= 0:
            return []
        sql = (
            f"{_SELECT} WHERE t.customer_id = ? AND t.timestamp < ? "
            "ORDER BY t.timestamp DESC, t.transaction_id DESC LIMIT ?"
        )
        with use_connection(self._source) as conn:
            rows = conn.execute(sql, (customer_id, format_timestamp(before), limit)).fetchall()
        return [_from_row(r) for r in reversed(rows)]

    def list(
        self,
        *,
        flagged: bool | None = None,
        risk_band: RiskBand | str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[tuple[Transaction, ScoreResult | None]]:
        """Transactions with their latest score, sorted by probability desc (unscored last), then
        timestamp desc. Filters apply to the latest score; any filter excludes unscored rows."""
        where, params = _score_filters(flagged, risk_band)
        sql = (
            f"SELECT {_COLS_SQL}, s.result_json FROM transactions t{_LATEST_SCORE_JOIN}"  # noqa: S608
            f"{where} ORDER BY (s.probability IS NULL), s.probability DESC, t.timestamp DESC, "
            "t.transaction_id LIMIT ? OFFSET ?"
        )
        with use_connection(self._source) as conn:
            rows = conn.execute(sql, (*params, max(0, limit), max(0, offset))).fetchall()
        out: list[tuple[Transaction, ScoreResult | None]] = []
        for row in rows:
            result_json = row[len(_COLUMNS)]
            score = ScoreResult.model_validate_json(result_json) if result_json else None
            out.append((_from_row(row), score))
        return out

    def count(self, *, flagged: bool | None = None, risk_band: RiskBand | str | None = None) -> int:
        """Total rows; with filters, rows whose latest score matches (same semantics as ``list``)."""
        if flagged is None and risk_band is None:
            sql, params = "SELECT COUNT(*) FROM transactions", []
        else:
            where, params = _score_filters(flagged, risk_band)
            sql = f"SELECT COUNT(*) FROM transactions t{_LATEST_SCORE_JOIN}{where}"  # noqa: S608
        with use_connection(self._source) as conn:
            return int(conn.execute(sql, params).fetchone()[0])

    def all(self, *, batch_size: int = 2000) -> Iterator[Transaction]:
        """All transactions ascending by ``(timestamp, transaction_id)``; streamed in batches."""
        with use_connection(self._source) as conn:
            cur = conn.execute(f"{_SELECT} ORDER BY t.timestamp, t.transaction_id")
            while True:
                batch = cur.fetchmany(batch_size)
                if not batch:
                    break
                for row in batch:
                    yield _from_row(row)

    def ids(self) -> list[str]:
        """All transaction ids ascending by ``(timestamp, transaction_id)``."""
        with use_connection(self._source) as conn:
            rows = conn.execute(
                "SELECT transaction_id FROM transactions ORDER BY timestamp, transaction_id"
            ).fetchall()
        return [r[0] for r in rows]
