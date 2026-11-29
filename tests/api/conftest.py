"""API test fixtures: an app wired to the tmp DB plus in-memory fakes for the ML / RAG / agent layers.

The real ``fraudintel.ml`` / ``fraudintel.agent`` components are never imported by these tests: every
provider that would lazily import them is replaced through ``app.dependency_overrides``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fraudintel.api import deps
from fraudintel.api.main import create_app
from fraudintel.config import Settings
from fraudintel.domain.investigation import (
    Decision,
    DecisionType,
    Evidence,
    Investigation,
    InvestigationStatus,
    Recommendation,
    RecommendedAction,
    compute_final_action,
    new_investigation_id,
    utc_now,
)
from fraudintel.domain.scoring import ModelMetrics, ScoreResult
from fraudintel.domain.transaction import FraudPattern, Transaction
from fraudintel.errors import ConflictError, NotFoundError
from fraudintel.storage.investigations_repo import InvestigationsRepo
from fraudintel.storage.scores_repo import ScoresRepo
from fraudintel.storage.transactions_repo import TransactionsRepo

API = "/api/v1"
TEST_KEY = "test-key"
AUTH = {"X-API-Key": TEST_KEY}


# ----------------------------------------------------------------------------- fakes


class FakeScorer:
    """``ml.scoring.FraudScorer`` stand-in backed by the real tmp repos."""

    def __init__(
        self,
        txn_repo: TransactionsRepo,
        scores_repo: ScoresRepo,
        make_score: Callable[..., ScoreResult],
        probability: float = 0.91,
    ) -> None:
        self.txn_repo = txn_repo
        self.scores_repo = scores_repo
        self.make_score = make_score
        self.probability = probability
        self.adhoc_calls: list[tuple[Transaction, bool]] = []
        self.error: Exception | None = None

    def score_transaction(self, txn: Transaction, *, persist: bool = False) -> ScoreResult:
        if self.error:
            raise self.error
        self.adhoc_calls.append((txn, persist))
        return self.make_score(txn.transaction_id, self.probability)

    def score_by_id(self, transaction_id: str, *, persist: bool = True) -> ScoreResult:
        if self.error:
            raise self.error
        if self.txn_repo.get(transaction_id) is None:
            raise NotFoundError(f"Transaction {transaction_id} not found")
        result = self.make_score(transaction_id, self.probability, scored_at=utc_now())
        if persist:
            self.scores_repo.add(result)
        return result


def make_metrics(version: str, pr_auc: float = 0.8) -> ModelMetrics:
    return ModelMetrics(
        model_version=version,
        backend="sklearn",
        trained_at=datetime(2026, 3, 1, tzinfo=UTC),
        n_train=2400,
        n_test=600,
        fraud_rate_train=0.03,
        fraud_rate_test=0.03,
        roc_auc=0.93,
        pr_auc=pr_auc,
        threshold=0.3,
        precision=0.7,
        recall=0.8,
        f1=0.75,
        confusion_matrix=[[570, 12], [4, 14]],
        feature_importance={"amount_zscore": 0.9, "geo_velocity_kmh": 0.4},
        data_seed=7,
    )


class FakeRegistry:
    def __init__(self, versions: list[ModelMetrics] | None = None, current: str | None = None) -> None:
        self.versions = versions or []
        self.current = current

    def current_version(self) -> str | None:
        return self.current

    def list_versions(self) -> list[ModelMetrics]:
        return list(self.versions)


def make_evidence(n: int = 2, mode: str = "lexical") -> list[Evidence]:
    return [
        Evidence(
            chunk_id=f"account_takeover_policy#detection-indicators-{i}",
            source="account_takeover_policy.md",
            title="Account Takeover Policy",
            section="Detection indicators",
            text=f"New device and password reset followed by a high-value transfer ({i}).",
            score=1.0 - i * 0.1,
            retrieval_mode=mode,  # type: ignore[arg-type]
        )
        for i in range(n)
    ]


class FakeRetriever:
    def __init__(self, results: list[Evidence] | None = None) -> None:
        self.results = make_evidence() if results is None else results
        self.calls: list[tuple[str, int]] = []

    def search(self, query: str, k: int = 4, *, sources: list[str] | None = None) -> list[Evidence]:
        self.calls.append((query, k))
        return self.results[:k]


class FakeInvestigationService:
    """``agent.service.InvestigationService`` stand-in that persists to the real tmp repos."""

    def __init__(
        self,
        settings: Settings,
        txn_repo: TransactionsRepo,
        inv_repo: InvestigationsRepo,
        make_score: Callable[..., ScoreResult],
    ) -> None:
        self.settings = settings
        self.txn_repo = txn_repo
        self.inv_repo = inv_repo
        self.make_score = make_score
        self.run_error: Exception | None = None
        self.run_calls: list[str] = []

    def create(self, transaction_id: str) -> Investigation:
        if self.txn_repo.get(transaction_id) is None:
            raise NotFoundError(f"Transaction {transaction_id} not found")
        active = self.inv_repo.active_for_txn(transaction_id)
        if active is not None:
            return active
        inv = Investigation(
            investigation_id=new_investigation_id(),
            transaction_id=transaction_id,
            status=InvestigationStatus.RUNNING,
        )
        self.inv_repo.save(inv)
        self.inv_repo.append_audit(inv.investigation_id, transaction_id, "investigation_started", "system")
        return inv

    def run(self, investigation_id: str) -> Investigation:
        self.run_calls.append(investigation_id)
        if self.run_error is not None:
            raise self.run_error
        inv = self.get(investigation_id)
        updated = inv.model_copy(
            update={
                "status": InvestigationStatus.AWAITING_APPROVAL,
                "score": self.make_score(inv.transaction_id, 0.92),
                # includes ground-truth-looking keys to prove the API scrubs them
                "history_summary": {"n_prior": 4, "is_fraud": True, "nested": [{"fraud_pattern": "x"}]},
                "evidence": make_evidence(),
                "narrative": "New device, foreign country, amount spike.",
                "narrative_source": "template",
                "recommendation": Recommendation(
                    action=RecommendedAction.BLOCK_AND_CONTACT,
                    rationale="High probability and account takeover indicators.",
                    suspected_patterns=[FraudPattern.ACCOUNT_TAKEOVER],
                    cited_chunk_ids=[make_evidence()[0].chunk_id],
                ),
                "updated_at": utc_now(),
            }
        )
        self.inv_repo.save(updated)
        self.inv_repo.append_audit(investigation_id, inv.transaction_id, "awaiting_approval", "system")
        return updated

    def decide(
        self,
        investigation_id: str,
        decision: DecisionType,
        analyst: str,
        notes: str = "",
        final_action: RecommendedAction | None = None,
    ) -> Investigation:
        inv = self.get(investigation_id)
        if inv.status is not InvestigationStatus.AWAITING_APPROVAL:
            raise ConflictError(f"{investigation_id} is not awaiting approval")
        dec = Decision(decision=decision, analyst=analyst, notes=notes, final_action=final_action)
        final = compute_final_action(dec, inv.recommendation)
        self.settings.reports_dir.mkdir(parents=True, exist_ok=True)
        report = self.settings.reports_dir / f"{investigation_id}.md"
        report.write_text(
            f"# Investigation {investigation_id}\n\nDecision: {decision.value} by {analyst}\n"
            f"Final action: {final.value}\n",
            encoding="utf-8",
        )
        done = inv.model_copy(
            update={
                "status": InvestigationStatus.COMPLETED,
                "decision": dec,
                "final_action": final,
                "report_path": str(report),
                "updated_at": utc_now(),
            }
        )
        self.inv_repo.save(done)
        self.inv_repo.append_audit(
            investigation_id, inv.transaction_id, "decision_recorded", analyst, {"decision": decision.value}
        )
        self.inv_repo.append_audit(investigation_id, inv.transaction_id, "report_generated", "system")
        return done

    def get(self, investigation_id: str) -> Investigation:
        inv = self.inv_repo.get(investigation_id)
        if inv is None:
            raise NotFoundError(f"Investigation {investigation_id} not found")
        return inv


def ingest_fake(records: list[dict[str, Any]]) -> dict[str, Any]:
    ok = [r for r in records if r.get("transaction_id")]
    return {
        "received": len(records),
        "accepted": len(ok),
        "rejected": len(records) - len(ok),
        "duplicates": 0,
        "errors": [
            {"row_index": i, "transaction_id": None, "errors": ["transaction_id: Field required"]}
            for i, r in enumerate(records)
            if not r.get("transaction_id")
        ],
    }


# ----------------------------------------------------------------------------- fixtures


@dataclass
class Fakes:
    scorer: FakeScorer
    registry: FakeRegistry
    retriever: FakeRetriever
    service: FakeInvestigationService
    ingest_calls: list[list[dict[str, Any]]] = field(default_factory=list)


@pytest.fixture
def app(tmp_settings: Settings) -> FastAPI:
    """Bare app (no overrides) bound to the isolated test settings."""
    return create_app(tmp_settings)


@pytest.fixture
def fakes(
    tmp_settings: Settings,
    txn_repo: TransactionsRepo,
    scores_repo: ScoresRepo,
    inv_repo: InvestigationsRepo,
    make_score_result: Callable[..., ScoreResult],
) -> Fakes:
    return Fakes(
        scorer=FakeScorer(txn_repo, scores_repo, make_score_result),
        registry=FakeRegistry([make_metrics("v1", 0.7), make_metrics("v2", 0.8)], current="v2"),
        retriever=FakeRetriever(),
        service=FakeInvestigationService(tmp_settings, txn_repo, inv_repo, make_score_result),
    )


@pytest.fixture
def wired_app(app: FastAPI, fakes: Fakes) -> FastAPI:
    """App whose ML / RAG / agent / ingest providers are fakes (repos stay real, on the tmp DB)."""

    def _ingest() -> Callable[[list[dict[str, Any]]], dict[str, Any]]:
        def _fn(records: list[dict[str, Any]]) -> dict[str, Any]:
            fakes.ingest_calls.append(list(records))
            return ingest_fake(records)

        return _fn

    app.dependency_overrides[deps.get_scorer] = lambda: fakes.scorer
    app.dependency_overrides[deps.get_registry] = lambda: fakes.registry
    app.dependency_overrides[deps.get_retriever] = lambda: fakes.retriever
    app.dependency_overrides[deps.get_investigation_service] = lambda: fakes.service
    app.dependency_overrides[deps.get_ingest_fn] = _ingest
    return app


@pytest.fixture
def client(wired_app: FastAPI) -> Iterator[TestClient]:
    with TestClient(wired_app) as c:
        yield c


@pytest.fixture
def raw_client(app: FastAPI) -> Iterator[TestClient]:
    """Client on the app with **no** overrides (real lazy loading; ML/agent may be absent or untrained)."""
    with TestClient(app) as c:
        yield c


@pytest.fixture
def seeded(
    ingested_transactions: list[Transaction],
    scores_repo: ScoresRepo,
    make_score_result: Callable[..., ScoreResult],
) -> list[Transaction]:
    """The 5 stored transactions; the first three scored (0.95 high, 0.5 medium, 0.1 low)."""
    for txn, p in zip(ingested_transactions[:3], (0.95, 0.5, 0.1), strict=True):
        scores_repo.add(make_score_result(txn.transaction_id, p))
    return ingested_transactions


def txn_payload(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "transaction_id": "TXN-99999999",
        "customer_id": "CUST-000001",
        "merchant_id": "MER-00001",
        "merchant_category": "electronics",
        "amount": "2499.99",
        "currency": "USD",
        "timestamp": "2026-02-01T10:00:00+00:00",
        "channel": "ecommerce",
        "device_id": "DEV-0000abcd",
        "country": "US",
        "latitude": 40.7,
        "longitude": -74.0,
    }
    data.update(overrides)
    return data


def report_path_for(settings: Settings, inv_id: str) -> Path:
    return settings.reports_dir / f"{inv_id}.md"
