"""API-only request/response models (ARCHITECTURE.md section 4.7).

Shared domain models (``ScoreResult``, ``ModelMetrics``, ``Evidence``, ``Investigation``, ``AuditEntry``) are
returned as-is. Transactions are always returned as ``TransactionOut``, which has **no** ground-truth label
fields (``is_fraud`` / ``fraud_pattern``): the synthetic labels never leave the backend.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from fraudintel.domain.investigation import (
    REJECT_NOTES_MIN_LENGTH,
    AuditEntry,
    DecisionType,
    Evidence,
    Investigation,
    InvestigationStatus,
    RecommendedAction,
)
from fraudintel.domain.scoring import ModelMetrics, RiskBand, ScoreResult
from fraudintel.domain.transaction import (
    LABEL_FIELDS,
    TRANSACTION_ID_PATTERN,
    Channel,
    MerchantCategory,
    Transaction,
)

_OUT = ConfigDict(extra="forbid", protected_namespaces=())
_IN = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ErrorResponse(BaseModel):
    detail: str
    code: str


# ----------------------------------------------------------------------------- health


class LLMStatus(BaseModel):
    provider: str | None
    available: bool


class EmbedderStatus(BaseModel):
    name: str | None
    available: bool


class PolicyIndexStatus(BaseModel):
    chunks: int
    embedder: str | None


class HealthResponse(BaseModel):
    model_config = _OUT

    status: Literal["ok"] = "ok"
    version: str
    model_version: str | None
    llm: LLMStatus
    embedder: EmbedderStatus
    policy_index: PolicyIndexStatus


# ----------------------------------------------------------------------------- transactions


class TransactionOut(BaseModel):
    """``Transaction`` without the synthetic ground-truth labels."""

    model_config = _OUT

    transaction_id: str
    customer_id: str
    merchant_id: str
    merchant_category: MerchantCategory
    amount: Decimal
    currency: str
    timestamp: datetime
    channel: Channel
    device_id: str
    country: str
    latitude: float
    longitude: float

    @classmethod
    def from_transaction(cls, txn: Transaction) -> TransactionOut:
        return cls.model_validate(txn.model_dump(exclude=set(LABEL_FIELDS)))


class TransactionSummary(TransactionOut):
    """Queue row: transaction (no labels) + latest score fields (``null`` if unscored)."""

    probability: float | None = None
    risk_band: RiskBand | None = None
    flagged: bool | None = None

    @classmethod
    def build(cls, txn: Transaction, score: ScoreResult | None) -> TransactionSummary:
        data = txn.model_dump(exclude=set(LABEL_FIELDS))
        if score is not None:
            data.update(probability=score.probability, risk_band=score.risk_band, flagged=score.flagged)
        return cls.model_validate(data)


class TransactionList(BaseModel):
    items: list[TransactionSummary]
    total: int
    limit: int
    offset: int


class HistorySummary(BaseModel):
    """Customer history strictly before the transaction."""

    n_prior: int
    last_30d_count: int
    avg_amount: float | None
    countries: list[str]
    devices: list[str]
    last_txn_at: datetime | None


class InvestigationRef(BaseModel):
    investigation_id: str
    status: InvestigationStatus
    updated_at: datetime


class TransactionDetail(BaseModel):
    transaction: TransactionOut
    score: ScoreResult | None
    history: HistorySummary
    investigations: list[InvestigationRef]


class IngestRequest(BaseModel):
    """Raw records (validated row by row by the ingestion service; invalid rows are rejected and counted)."""

    model_config = ConfigDict(extra="forbid")

    records: list[dict[str, Any]] = Field(min_length=1, description="1..ingest_max_records (5000) records")


class RejectedRecordOut(BaseModel):
    row_index: int
    transaction_id: str | None
    errors: list[str]


class IngestReportOut(BaseModel):
    received: int
    accepted: int
    rejected: int
    duplicates: int
    errors: list[RejectedRecordOut]


# ----------------------------------------------------------------------------- model


class ModelVersions(BaseModel):
    model_config = _OUT

    current: str | None
    versions: list[ModelMetrics]


# ----------------------------------------------------------------------------- policies


class PolicyDocument(BaseModel):
    source: str
    title: str | None
    n_chunks: int


class PolicyList(BaseModel):
    documents: list[PolicyDocument]


class PolicySearchResponse(BaseModel):
    query: str
    results: list[Evidence]
    retrieval_mode: Literal["vector", "lexical"] | None
    """``null`` when nothing was retrieved (e.g. empty index)."""


# ----------------------------------------------------------------------------- investigations


class StartInvestigationRequest(BaseModel):
    model_config = _IN

    transaction_id: str = Field(pattern=TRANSACTION_ID_PATTERN)


class DecisionRequest(BaseModel):
    """Analyst decision. Same rules as ``domain.investigation.Decision`` (``decided_at`` is server-set)."""

    model_config = _IN

    decision: DecisionType
    analyst: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9 ._@-]+$")
    notes: str = Field(default="", max_length=2000)
    final_action: RecommendedAction | None = None

    @model_validator(mode="after")
    def _semantics(self) -> DecisionRequest:
        if self.decision is DecisionType.OVERRIDE and self.final_action is None:
            raise ValueError("final_action is required when decision is 'override'")
        if self.decision is not DecisionType.OVERRIDE and self.final_action is not None:
            raise ValueError("final_action must be omitted unless decision is 'override'")
        if self.decision is DecisionType.REJECT and len(self.notes.strip()) < REJECT_NOTES_MIN_LENGTH:
            raise ValueError(
                f"notes (at least {REJECT_NOTES_MIN_LENGTH} characters) are required when decision is 'reject'"
            )
        return self


class InvestigationList(BaseModel):
    items: list[Investigation]
    total: int
    limit: int
    offset: int


# ----------------------------------------------------------------------------- audit


class AuditList(BaseModel):
    items: list[AuditEntry]
