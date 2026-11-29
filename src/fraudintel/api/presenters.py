"""Pure helpers that shape domain objects into API responses (kept out of route handlers)."""

from __future__ import annotations

import importlib
import logging
from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from fraudintel.api.schemas import HistorySummary, IngestReportOut
from fraudintel.domain.investigation import Investigation
from fraudintel.domain.transaction import LABEL_FIELDS, Transaction
from fraudintel.errors import NotFoundError
from fraudintel.storage.transactions_repo import TransactionsRepo

__all__ = [
    "load_report_markdown",
    "public_investigation",
    "strip_labels",
    "summarize_history",
    "to_ingest_report",
]

log = logging.getLogger(__name__)

_LABELS = frozenset(LABEL_FIELDS)


def summarize_history(txn: Transaction, history: Sequence[Transaction]) -> HistorySummary:
    """Summary of the customer's transactions strictly before ``txn`` (``history`` ascending)."""
    prior = [h for h in history if h.timestamp < txn.timestamp]
    window_start = txn.timestamp - timedelta(days=30)
    avg = float(sum((h.amount for h in prior), Decimal(0)) / len(prior)) if prior else None
    return HistorySummary(
        n_prior=len(prior),
        last_30d_count=sum(1 for h in prior if h.timestamp >= window_start),
        avg_amount=round(avg, 2) if avg is not None else None,
        countries=sorted({h.country for h in prior}),
        devices=sorted({h.device_id for h in prior}),
        last_txn_at=prior[-1].timestamp if prior else None,
    )


def strip_labels(value: Any) -> Any:
    """Recursively drop ground-truth label keys from dicts/lists (defence in depth)."""
    if isinstance(value, dict):
        return {k: strip_labels(v) for k, v in value.items() if k not in _LABELS}
    if isinstance(value, list):
        return [strip_labels(v) for v in value]
    return value


def public_investigation(inv: Investigation) -> Investigation:
    """Copy of ``inv`` safe to return: free-form dicts are scrubbed of label keys."""
    if inv.history_summary is None:
        return inv
    return inv.model_copy(update={"history_summary": strip_labels(inv.history_summary)})


def load_report_markdown(inv: Investigation, reports_dir: Path, txn_repo: TransactionsRepo) -> str:
    """Markdown of a completed investigation's report.

    Reads ``inv.report_path`` only if it resolves inside ``reports_dir`` (no path traversal via a tampered
    DB row). If the file is gone, re-renders it with ``reports.markdown.render_report`` when available.
    Raises ``NotFoundError`` otherwise.
    """
    root = reports_dir.resolve()
    if inv.report_path:
        candidate = Path(inv.report_path)
        if not candidate.is_absolute():
            candidate = root / candidate
        candidate = candidate.resolve()
        if candidate.is_relative_to(root) and candidate.is_file():
            return candidate.read_text(encoding="utf-8")
        if not candidate.is_relative_to(root):
            log.warning(
                "report path outside reports_dir ignored", extra={"investigation_id": inv.investigation_id}
            )
    try:
        render_report = importlib.import_module("fraudintel.reports.markdown").render_report
    except (ImportError, AttributeError):
        render_report = None
    txn = txn_repo.get(inv.transaction_id)
    if render_report is None or txn is None:
        raise NotFoundError(f"Report file for investigation {inv.investigation_id} not found")
    return str(render_report(inv, txn))


def to_ingest_report(report: Any) -> IngestReportOut:
    if isinstance(report, BaseModel):
        report = report.model_dump(mode="json")
    if isinstance(report, dict):
        return IngestReportOut.model_validate(report)
    return IngestReportOut.model_validate(report, from_attributes=True)
