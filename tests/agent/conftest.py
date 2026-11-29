"""Fakes for agent tests: scorer (FraudScorer interface, ARCHITECTURE 4.3) and LLMs."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from fraudintel.agent.service import InvestigationService
from fraudintel.domain.scoring import RiskBand, ScoreResult, ShapContribution, risk_band_for
from fraudintel.domain.transaction import Transaction
from fraudintel.errors import ModelNotTrainedError
from fraudintel.llm.base import LLMUnavailableError
from fraudintel.llm.fallback import HashingEmbedder
from fraudintel.rag.indexer import index_policies
from fraudintel.rag.retriever import PolicyRetriever

ATO_DRIVERS = [
    ("is_new_device", 1.0, 1.6, "Transaction from a device never seen for this customer"),
    ("is_foreign_country", 1.0, 1.1, "Transaction in a country other than the customer's home country"),
    ("amount_zscore_customer", 4.2, 0.7, "Amount is 4.2σ above the customer's mean"),
    ("hour_of_day", 3.0, 0.2, "Transaction at 03:00"),
    ("n_prior_txns", 40.0, -0.3, "40 prior transactions"),
]


class FakeScorer:
    """Implements ``score_transaction(txn, *, persist)`` like ``ml.scoring.FraudScorer``."""

    def __init__(
        self, probability: float = 0.92, drivers: list[tuple[str, float, float, str]] | None = None
    ) -> None:
        self.probability = probability
        self.drivers = ATO_DRIVERS if drivers is None else drivers
        self.calls: list[tuple[str, bool]] = []
        self.error: Exception | None = None

    def score_transaction(self, txn: Transaction, *, persist: bool = False) -> ScoreResult:
        self.calls.append((txn.transaction_id, persist))
        if self.error is not None:
            raise self.error
        band = risk_band_for(self.probability, 0.30, 0.70)
        return ScoreResult(
            transaction_id=txn.transaction_id,
            probability=self.probability,
            risk_band=band,
            flagged=band is not RiskBand.LOW,
            model_version="v1",
            base_value=-3.0,
            top_contributions=[
                ShapContribution(feature=f, value=v, contribution=c, description=d)
                for f, v, c, d in self.drivers
            ],
            features={f: v for f, v, _, _ in self.drivers},
            scored_at=datetime(2026, 3, 1, tzinfo=UTC),
        )


class FakeLLM:
    """Returns canned JSON; records prompts."""

    name = "fake:llm"

    def __init__(self, response: Any = None, *, available: bool = True) -> None:
        self.response = response
        self.available = available
        self.calls: list[tuple[str, str]] = []

    def is_available(self) -> bool:
        return self.available

    def generate_json(self, system: str, user: str, schema: dict, *, temperature: float = 0.0) -> dict:
        self.calls.append((system, user))
        if isinstance(self.response, Exception):
            raise self.response
        if callable(self.response):
            return self.response(system, user)
        return self.response


class FailingLLM(FakeLLM):
    def __init__(self) -> None:
        super().__init__(LLMUnavailableError("connection refused"))


@pytest.fixture
def ato_txn(txn_repo: Any, make_transaction: Callable[..., Transaction]) -> Transaction:
    """3 normal prior transactions + one suspicious foreign/new-device transaction (stored)."""
    history = [make_transaction() for _ in range(3)]
    txn = make_transaction(
        amount="2500.00",
        country="RO",
        device_id="DEV-deadbeef",
        merchant_category="electronics",
        channel="ecommerce",
    )
    txn_repo.upsert_many([*history, txn])
    return txn


@pytest.fixture
def retriever(tmp_settings: Any, db: Any) -> PolicyRetriever:
    index_policies(tmp_settings, embedder=HashingEmbedder(tmp_settings.hashing_embed_dim))
    return PolicyRetriever.from_settings(tmp_settings)


@pytest.fixture
def make_service(
    tmp_settings: Any, txn_repo: Any, inv_repo: Any, retriever: PolicyRetriever
) -> Callable[..., Any]:
    def _make(
        *, scorer: Any = None, llm: Any = None, checkpointer: Any = None, retriever_override: Any = None
    ) -> InvestigationService:
        from fraudintel.llm.fallback import TemplateLLM

        return InvestigationService(
            tmp_settings,
            scorer or FakeScorer(),
            retriever_override or retriever,
            llm or TemplateLLM(),
            txn_repo,
            inv_repo,
            checkpointer if checkpointer is not None else InMemorySaver(),
        )

    return _make


__all__ = ["ATO_DRIVERS", "FailingLLM", "FakeLLM", "FakeScorer", "ModelNotTrainedError"]
