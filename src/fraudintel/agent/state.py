"""LangGraph state for one investigation (ARCHITECTURE.md 6.2).

Only JSON-serialisable values are stored so checkpoints stay portable (SQLite now, Postgres on AWS).
Ground-truth labels (``is_fraud``/``fraud_pattern``) are never placed in the state.
"""

from __future__ import annotations

from typing import Any, TypedDict

__all__ = ["InvestigationState"]


class InvestigationState(TypedDict, total=False):
    investigation_id: str
    transaction_id: str
    transaction: dict[str, Any]
    """``Transaction.without_labels()``."""
    history_summary: dict[str, Any]
    """n_prior, last_30d_count, avg_amount, std_amount, median_amount, countries, devices, last_txn_at."""
    score: dict[str, Any]
    """``ScoreResult.model_dump(mode="json")``."""
    suspected_patterns: list[str]
    recommended_action: str
    """Deterministic action (``rules.choose_action``), computed once in ``retrieve_evidence`` and
    reused by ``assess_risk`` (facts) and ``recommend`` (consistency check); optional key: older
    checkpoints may lack it, in which case it is recomputed."""
    evidence: list[dict[str, Any]]
    narrative: str
    narrative_source: str
    """``"llm"`` | ``"template"``."""
    narrative_cited_ids: list[str]
    recommendation: dict[str, Any]
    decision: dict[str, Any] | None
    final_action: str | None
    report_path: str | None
    error: str | None
