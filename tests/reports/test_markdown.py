"""Markdown report rendering (AC8) and safe writing."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from fraudintel.domain.investigation import (
    Decision,
    DecisionType,
    Evidence,
    Investigation,
    InvestigationStatus,
    Recommendation,
    RecommendedAction,
)
from fraudintel.domain.transaction import FraudPattern, Transaction
from fraudintel.reports.markdown import render_report, report_path_for, write_report


def _inv(score: Any, **overrides: Any) -> Investigation:
    data: dict[str, Any] = {
        "investigation_id": "INV-0123456789ab",
        "transaction_id": "TXN-00000001",
        "status": InvestigationStatus.AWAITING_APPROVAL,
        "score": score,
        "history_summary": {
            "n_prior": 3,
            "avg_amount": 42.5,
            "countries": ["US"],
            "devices": ["DEV-0000abcd"],
        },
        "evidence": [
            Evidence(
                chunk_id="account_takeover_policy#detection-indicators-0",
                source="account_takeover_policy.md",
                title="Account Takeover Policy",
                section="2. Detection Indicators",
                text="New device | foreign country. <script>alert(1)</script>",
                score=0.71,
                retrieval_mode="vector",
            )
        ],
        "narrative": "Risky.\n<img src=x onerror=alert(1)>Second line.",
        "narrative_source": "llm",
        "recommendation": Recommendation(
            action=RecommendedAction.ESCALATE_COMPLIANCE,
            rationale="High band and ATO.",
            suspected_patterns=[FraudPattern.ACCOUNT_TAKEOVER],
            cited_chunk_ids=["account_takeover_policy#detection-indicators-0"],
        ),
    }
    data.update(overrides)
    return Investigation(**data)


@pytest.fixture
def txn(make_transaction: Callable[..., Transaction]) -> Transaction:
    return make_transaction()


@pytest.fixture
def score(make_score_result: Callable[..., Any]) -> Any:
    return make_score_result("TXN-00000001", probability=0.91)


def test_pending_report(score: Any, txn: Transaction) -> None:
    md = render_report(_inv(score), txn)
    assert md.startswith("# Fraud Investigation Report: INV-0123456789ab")
    assert "Pending analyst decision" in md
    assert "escalate_to_compliance" in md
    assert "account_takeover_policy.md" in md and "account_takeover_policy#detection-indicators-0" in md
    for i in range(5):
        assert f"`feature_{i}`" in md
    assert "Narrative source: local LLM" in md


def test_completed_report_contains_decision(score: Any, txn: Transaction) -> None:
    decision = Decision(
        decision=DecisionType.OVERRIDE,
        analyst="dana",
        notes="Block | only",
        final_action=RecommendedAction.BLOCK_AND_CONTACT,
    )
    inv = _inv(
        score,
        status=InvestigationStatus.COMPLETED,
        decision=decision,
        final_action=RecommendedAction.BLOCK_AND_CONTACT,
    )
    md = render_report(inv, txn)
    assert "**OVERRIDE**" in md
    assert "**block_card_and_contact_customer**" in md
    assert "| Analyst | dana |" in md
    assert "> Block | only" in md


def test_report_escapes_untrusted_text(score: Any, txn: Transaction) -> None:
    md = render_report(_inv(score), txn)
    assert "<script>" not in md and "<img" not in md
    assert "alert(1)" in md  # tag stripped, text kept as inert plain text
    assert "> Risky." in md and "> Second line." in md


def test_report_without_evidence_or_score(txn: Transaction) -> None:
    md = render_report(_inv(None, evidence=[], narrative=None, narrative_source=None), txn)
    assert "No policy evidence indexed or retrieved" in md
    assert "No model score was recorded" in md
    assert "No narrative was produced" in md


def test_write_report_atomic_and_safe_path(score: Any, txn: Transaction, tmp_path: Path) -> None:
    out = tmp_path / "reports"
    inv = _inv(score)
    path = write_report(inv, txn, out)
    assert path == out / "INV-0123456789ab.md"
    assert path.read_text(encoding="utf-8") == render_report(inv, txn)
    assert [p.name for p in out.iterdir()] == ["INV-0123456789ab.md"]  # no temp files left
    with pytest.raises(ValueError):
        report_path_for("../../etc/passwd", out)
