"""Scores repository (``scores`` table; append-only history, latest = MAX(id) per transaction).

Security: ``# noqa: S608`` lines build SQL only from module constants and ``?`` placeholders;
every value is a bound parameter (ARCHITECTURE.md section 7.4).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from typing import Any

from fraudintel.domain.scoring import ScoreResult
from fraudintel.domain.transaction import format_timestamp
from fraudintel.errors import NotFoundError
from fraudintel.storage.db import ConnectionSource, use_connection

__all__ = ["ScoresRepo"]

_INSERT = (
    "INSERT INTO scores (transaction_id, model_version, probability, risk_band, flagged, result_json, scored_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?)"
)


def _to_row(r: ScoreResult) -> tuple[Any, ...]:
    return (
        r.transaction_id,
        r.model_version,
        float(r.probability),
        r.risk_band.value,
        int(r.flagged),
        r.model_dump_json(),
        format_timestamp(r.scored_at),
    )


class ScoresRepo:
    def __init__(self, source: ConnectionSource) -> None:
        self._source = source

    def add(self, r: ScoreResult) -> None:
        """Persist a score. Raises ``NotFoundError`` if the transaction is not ingested (FK)."""
        self.add_many([r])

    def add_many(self, results: Sequence[ScoreResult]) -> int:
        """Persist many scores in one transaction; returns the number written.
        Raises ``NotFoundError`` (nothing written) if any transaction is not ingested."""
        if not results:
            return 0
        try:
            with use_connection(self._source) as conn:
                conn.executemany(_INSERT, [_to_row(r) for r in results])
        except sqlite3.IntegrityError as exc:
            raise NotFoundError("cannot store score: transaction not found") from exc
        return len(results)

    def latest(self, txn_id: str) -> ScoreResult | None:
        with use_connection(self._source) as conn:
            row = conn.execute(
                "SELECT result_json FROM scores WHERE transaction_id = ? ORDER BY id DESC LIMIT 1",
                (txn_id,),
            ).fetchone()
        return ScoreResult.model_validate_json(row[0]) if row else None

    def latest_many(self, txn_ids: Sequence[str]) -> dict[str, ScoreResult]:
        """Latest score per id for the given ids (ids without a score are absent)."""
        out: dict[str, ScoreResult] = {}
        ids = list(dict.fromkeys(txn_ids))
        with use_connection(self._source) as conn:
            for start in range(0, len(ids), 500):
                chunk = ids[start : start + 500]
                marks = ", ".join("?" * len(chunk))
                rows = conn.execute(
                    "SELECT s.transaction_id, s.result_json FROM scores s WHERE s.id IN "  # noqa: S608
                    f"(SELECT MAX(id) FROM scores WHERE transaction_id IN ({marks}) GROUP BY transaction_id)",
                    chunk,
                ).fetchall()
                out.update({r[0]: ScoreResult.model_validate_json(r[1]) for r in rows})
        return out

    def history(self, txn_id: str, limit: int = 50) -> list[ScoreResult]:
        """All scores of a transaction, newest first."""
        with use_connection(self._source) as conn:
            rows = conn.execute(
                "SELECT result_json FROM scores WHERE transaction_id = ? ORDER BY id DESC LIMIT ?",
                (txn_id, limit),
            ).fetchall()
        return [ScoreResult.model_validate_json(r[0]) for r in rows]

    def count(self) -> int:
        """Number of score rows (all versions, including re-scores)."""
        with use_connection(self._source) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM scores").fetchone()[0])

    def count_scored_transactions(self) -> int:
        """Number of distinct transactions with at least one score."""
        with use_connection(self._source) as conn:
            return int(conn.execute("SELECT COUNT(DISTINCT transaction_id) FROM scores").fetchone()[0])
