"""Validated ingestion of transaction records (ARCHITECTURE.md section 4.4, AC2).

Each record is validated with the ``Transaction`` pydantic model. Invalid records are rejected and
counted with reasons; valid ones are persisted with ``INSERT OR IGNORE`` (re-ingestion is
idempotent; already-present ids are counted as ``duplicates``).

Counting: ``received == accepted + rejected + duplicates`` where ``accepted`` is the number of
newly inserted rows.
"""

from __future__ import annotations

import csv
import logging
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import pydantic
from pydantic import BaseModel, ConfigDict

from fraudintel.domain.transaction import Transaction
from fraudintel.errors import ValidationError
from fraudintel.storage.transactions_repo import TransactionsRepo

__all__ = [
    "MAX_REPORTED_ERRORS",
    "IngestReport",
    "RejectedRecord",
    "ingest_csv",
    "ingest_records",
    "validate_record",
    "validate_records",
]

log = logging.getLogger(__name__)

MAX_REPORTED_ERRORS = 100
_BATCH = 2000
_MAX_ERRORS_PER_RECORD = 10
_MAX_ERROR_LEN = 300


class RejectedRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row_index: int
    """0-based index of the record in the input (for CSV: data row, header excluded)."""
    transaction_id: str | None
    errors: list[str]


class IngestReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    received: int
    accepted: int
    """Valid records newly inserted."""
    rejected: int
    """Records that failed validation."""
    duplicates: int
    """Valid records whose ``transaction_id`` was already stored (or repeated in this input)."""
    errors: list[RejectedRecord]
    """First ``MAX_REPORTED_ERRORS`` rejections."""
    rejection_reasons: dict[str, int] = {}
    """Count of rejected records per offending field (e.g. ``{"amount": 3}``); a record can count
    under several fields."""


def _clean(record: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in record.items():
        if key is None:  # csv.DictReader puts surplus cells under the None key
            out["__extra_cells__"] = value
            continue
        k = str(key).strip()
        if isinstance(value, str):
            value = value.strip()
            if value == "" and k in ("is_fraud", "fraud_pattern"):
                value = None
        out[k] = value
    return out


def _format_error(err: Mapping[str, Any]) -> tuple[str, str]:
    loc = ".".join(str(p) for p in err.get("loc", ())) or "record"
    msg = str(err.get("msg", "invalid"))
    if msg.startswith("Value error, "):
        msg = msg.removeprefix("Value error, ")
    return loc, f"{loc}: {msg}"[:_MAX_ERROR_LEN]


def validate_record(record: Mapping[str, Any]) -> Transaction | list[str]:
    """Return a ``Transaction`` or the list of error messages (``"field: reason"``)."""
    if not isinstance(record, Mapping):
        return ["record: must be an object"]
    try:
        return Transaction.model_validate(_clean(record))
    except pydantic.ValidationError as exc:
        return [_format_error(e)[1] for e in exc.errors()[:_MAX_ERRORS_PER_RECORD]]


def _rejected(i: int, record: Any, errors: list[str]) -> RejectedRecord:
    txn_id = record.get("transaction_id") if isinstance(record, Mapping) else None
    txn_id = str(txn_id).strip()[:64] if txn_id not in (None, "") else None
    return RejectedRecord(row_index=i, transaction_id=txn_id or None, errors=errors)


def validate_records(records: Iterable[Mapping[str, Any]]) -> tuple[list[Transaction], list[RejectedRecord]]:
    """Validate every record. Returns ``(valid_transactions, rejected_records)`` (all rejections)."""
    valid: list[Transaction] = []
    rejected: list[RejectedRecord] = []
    for i, record in enumerate(records):
        result = validate_record(record)
        if isinstance(result, Transaction):
            valid.append(result)
        else:
            rejected.append(_rejected(i, record, result))
    return valid, rejected


def ingest_records(records: Iterable[Mapping[str, Any]], repo: TransactionsRepo) -> IngestReport:
    """Validate and persist records in batches. Never raises for bad records (they are counted)."""
    received = accepted = duplicates = rejected = 0
    errors: list[RejectedRecord] = []
    reasons: dict[str, int] = {}
    batch: list[Transaction] = []

    def flush() -> None:
        nonlocal accepted, duplicates
        if batch:
            inserted, dups = repo.upsert_many(batch)
            accepted += inserted
            duplicates += dups
            batch.clear()

    for i, record in enumerate(records):
        received += 1
        result = validate_record(record)
        if isinstance(result, Transaction):
            batch.append(result)
            if len(batch) >= _BATCH:
                flush()
            continue
        rejected += 1
        for field in sorted({msg.split(":", 1)[0].split(".", 1)[0] for msg in result}):
            reasons[field] = reasons.get(field, 0) + 1
        if len(errors) < MAX_REPORTED_ERRORS:
            errors.append(_rejected(i, record, result))
    flush()
    report = IngestReport(
        received=received,
        accepted=accepted,
        rejected=rejected,
        duplicates=duplicates,
        errors=errors,
        rejection_reasons=dict(sorted(reasons.items())),
    )
    log.info(
        "ingest complete",
        extra={"received": received, "accepted": accepted, "rejected": rejected, "duplicates": duplicates},
    )
    return report


class _CountingReader:
    """Iterates a ``csv.DictReader`` while counting the data rows successfully read."""

    def __init__(self, reader: csv.DictReader[str]) -> None:
        self.reader = reader
        self.rows_read = 0

    def __iter__(self) -> _CountingReader:
        return self

    def __next__(self) -> dict[str | Any, str | Any]:
        row = next(self.reader)
        self.rows_read += 1
        return row


def ingest_csv(path: Path | str, repo: TransactionsRepo) -> IngestReport:
    """Stream a CSV (header row required) through ``ingest_records``.

    Raises ``ValidationError`` if the file has no header, lacks required columns, is not valid UTF-8,
    or is malformed CSV (e.g. an unterminated quote or an over-long field). For a mid-stream failure
    the error ``context`` carries ``row_number`` (1-based data row that failed, header excluded),
    ``line_number`` (physical line reached by the parser) and ``rows_read`` (rows read before it).
    Batches flushed before the failure stay stored; re-running after fixing the file is safe because
    ingestion is idempotent.
    """
    path = Path(path)
    counter: _CountingReader | None = None
    reader: csv.DictReader[str] | None = None
    try:
        with path.open(newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            header = [h.strip() for h in (reader.fieldnames or [])]
            required = {name for name, f in Transaction.model_fields.items() if f.is_required()}
            missing = sorted(required - set(header))
            if missing:
                raise ValidationError(
                    f"CSV is missing required columns: {', '.join(missing)}", context={"missing": missing}
                )
            counter = _CountingReader(reader)
            return ingest_records(counter, repo)
    except (UnicodeDecodeError, csv.Error) as exc:
        rows_read = counter.rows_read if counter is not None else 0
        line = reader.line_num if reader is not None else 0
        kind = "not valid UTF-8" if isinstance(exc, UnicodeDecodeError) else "malformed CSV"
        context = {"row_number": rows_read + 1, "line_number": line, "rows_read": rows_read, "reason": kind}
        log.warning("ingest aborted", extra=context)
        raise ValidationError(
            f"CSV is {kind} at data row {rows_read + 1} (after {rows_read} rows read)", context=context
        ) from exc
