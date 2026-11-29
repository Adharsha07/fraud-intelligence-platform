"""Investigation domain models (ARCHITECTURE.md section 4.5).

Shared pydantic v2 models for policy evidence, deterministic recommendations, the
human decision (approve / reject / override), the investigation read model and
append-only audit entries.

Final-action semantics (ADR-008, human approval mandatory):

* ``APPROVE``  -> the recommended action is applied (``recommendation.action``).
* ``REJECT``   -> the recommendation is rejected; the transaction is cleared
  (``RecommendedAction.CLEAR``). Notes of at least 5 non-blank characters are required.
* ``OVERRIDE`` -> the analyst-chosen ``final_action`` is applied (required).
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from fraudintel.domain.scoring import ScoreResult
from fraudintel.domain.transaction import FraudPattern

__all__ = [
    "ACTIVE_STATUSES",
    "INVESTIGATION_ID_PATTERN",
    "REJECT_NOTES_MIN_LENGTH",
    "AuditEntry",
    "AuditEvent",
    "Decision",
    "DecisionType",
    "Evidence",
    "Investigation",
    "InvestigationStatus",
    "Recommendation",
    "RecommendedAction",
    "compute_final_action",
    "is_valid_investigation_id",
    "new_investigation_id",
    "utc_now",
]

INVESTIGATION_ID_PATTERN = r"^INV-[0-9a-f]{12}$"
REJECT_NOTES_MIN_LENGTH = 5
_INVESTIGATION_ID_RE = re.compile(INVESTIGATION_ID_PATTERN)

_MODEL_CONFIG = ConfigDict(frozen=False, extra="forbid")


def utc_now() -> datetime:
    """Current time as a tz-aware UTC datetime."""
    return datetime.now(UTC)


def new_investigation_id() -> str:
    """Return a new investigation id: ``"INV-"`` + 12 lowercase hex chars (uuid4)."""
    return f"INV-{uuid.uuid4().hex[:12]}"


def _to_utc(value: datetime) -> datetime:
    """Normalise to tz-aware UTC; naive datetimes (e.g. read back from SQLite) are assumed UTC."""
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


# --------------------------------------------------------------------------- evidence


class Evidence(BaseModel):
    """A retrieved policy chunk cited as evidence. Its text is untrusted data."""

    model_config = _MODEL_CONFIG

    chunk_id: str = Field(min_length=1, max_length=256)
    """``"{doc_stem}#{section_slug}-{n}"``, e.g. ``"account_takeover_policy#detection-indicators-0"``."""
    source: str = Field(min_length=1, max_length=256)
    """File name, e.g. ``"account_takeover_policy.md"``."""
    title: str = Field(max_length=512)
    section: str = Field(max_length=512)
    text: str = Field(max_length=4000)
    """Chunk text (nominally <= ~1200 chars; hard cap 4000 as a safety bound)."""
    score: float
    retrieval_mode: Literal["vector", "lexical"]


# --------------------------------------------------------------------- recommendation


class RecommendedAction(StrEnum):
    """Actions the deterministic recommendation matrix (and analyst overrides) may choose."""

    CLEAR = "clear"
    MONITOR = "monitor"
    STEP_UP_AUTH = "step_up_auth"
    BLOCK_AND_CONTACT = "block_card_and_contact_customer"
    ESCALATE_COMPLIANCE = "escalate_to_compliance"


class Recommendation(BaseModel):
    """Deterministic recommendation produced by ``agent.rules.recommend`` (never by the LLM)."""

    model_config = _MODEL_CONFIG

    action: RecommendedAction
    rationale: str = Field(min_length=1, max_length=4000)
    suspected_patterns: list[FraudPattern] = Field(default_factory=list)
    cited_chunk_ids: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- decision


class DecisionType(StrEnum):
    """Human decision on a recommendation."""

    APPROVE = "approve"
    REJECT = "reject"
    OVERRIDE = "override"


class Decision(BaseModel):
    """Analyst decision used to resume the workflow from ``human_review``.

    Validation:
    * ``OVERRIDE`` requires ``final_action``; ``APPROVE``/``REJECT`` must leave it ``None``.
    * ``REJECT`` requires ``notes`` with at least 5 non-whitespace-trimmed characters.
    """

    model_config = _MODEL_CONFIG

    decision: DecisionType
    analyst: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9 ._@-]+$")
    notes: str = Field(default="", max_length=2000)
    final_action: RecommendedAction | None = None
    decided_at: datetime = Field(default_factory=utc_now)

    @field_validator("decided_at")
    @classmethod
    def _decided_at_utc(cls, value: datetime) -> datetime:
        return _to_utc(value)

    @model_validator(mode="after")
    def _check_semantics(self) -> Decision:
        if self.decision is DecisionType.OVERRIDE:
            if self.final_action is None:
                raise ValueError("final_action is required when decision is 'override'")
        elif self.final_action is not None:
            raise ValueError("final_action must be omitted unless decision is 'override'")
        if self.decision is DecisionType.REJECT and len(self.notes.strip()) < REJECT_NOTES_MIN_LENGTH:
            raise ValueError(
                f"notes (at least {REJECT_NOTES_MIN_LENGTH} characters) are required when decision is 'reject'"
            )
        return self

    def resolve_final_action(self, recommendation: Recommendation | None) -> RecommendedAction:
        """Apply the final-action semantics to ``recommendation``.

        Raises ``ValueError`` if ``APPROVE`` is used without a recommendation.
        """
        return compute_final_action(self, recommendation)


def compute_final_action(decision: Decision, recommendation: Recommendation | None) -> RecommendedAction:
    """APPROVE -> recommendation.action; REJECT -> CLEAR; OVERRIDE -> decision.final_action."""
    if decision.decision is DecisionType.APPROVE:
        if recommendation is None:
            raise ValueError("cannot approve: no recommendation present")
        return recommendation.action
    if decision.decision is DecisionType.REJECT:
        return RecommendedAction.CLEAR
    # OVERRIDE: final_action is guaranteed non-None by Decision validation.
    if decision.final_action is None:
        raise ValueError("override decision without final_action")
    return decision.final_action


# ---------------------------------------------------------------------- investigation


class InvestigationStatus(StrEnum):
    """Lifecycle status of an investigation (read model in the ``investigations`` table)."""

    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    COMPLETED = "completed"
    FAILED = "failed"


ACTIVE_STATUSES: frozenset[InvestigationStatus] = frozenset(
    {InvestigationStatus.RUNNING, InvestigationStatus.AWAITING_APPROVAL}
)


class Investigation(BaseModel):
    """Full investigation snapshot (stored as ``payload_json`` and returned by the API)."""

    model_config = _MODEL_CONFIG

    investigation_id: str = Field(pattern=INVESTIGATION_ID_PATTERN)
    transaction_id: str = Field(min_length=1)
    status: InvestigationStatus
    score: ScoreResult | None = None
    history_summary: dict[str, Any] | None = None
    evidence: list[Evidence] = Field(default_factory=list)
    narrative: str | None = None
    narrative_source: Literal["llm", "template"] | None = None
    recommendation: Recommendation | None = None
    decision: Decision | None = None
    final_action: RecommendedAction | None = None
    report_path: str | None = None
    error: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @field_validator("created_at", "updated_at")
    @classmethod
    def _timestamps_utc(cls, value: datetime) -> datetime:
        return _to_utc(value)

    @model_validator(mode="after")
    def _check_consistency(self) -> Investigation:
        if self.status is InvestigationStatus.COMPLETED and (
            self.decision is None or self.final_action is None
        ):
            raise ValueError("a completed investigation requires decision and final_action")
        if self.decision is not None and self.final_action is not None:
            expected = compute_final_action(self.decision, self.recommendation)
            if expected is not self.final_action:
                raise ValueError(
                    f"final_action {self.final_action.value!r} is inconsistent with decision "
                    f"{self.decision.decision.value!r} (expected {expected.value!r})"
                )
        return self

    @property
    def is_active(self) -> bool:
        """True while running or awaiting approval."""
        return self.status in ACTIVE_STATUSES


# ------------------------------------------------------------------------------ audit


class AuditEvent(StrEnum):
    """Known audit events (``audit_log.event``)."""

    INVESTIGATION_STARTED = "investigation_started"
    AWAITING_APPROVAL = "awaiting_approval"
    DECISION_RECORDED = "decision_recorded"
    REPORT_GENERATED = "report_generated"
    INVESTIGATION_FAILED = "investigation_failed"


class AuditEntry(BaseModel):
    """One row of the append-only ``audit_log`` table."""

    model_config = _MODEL_CONFIG

    id: int
    investigation_id: str
    transaction_id: str
    event: str
    """One of ``AuditEvent`` values (kept as ``str`` per contract)."""
    actor: str
    """``"system"`` or the analyst name."""
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def _created_at_utc(cls, value: datetime) -> datetime:
        return _to_utc(value)


def is_valid_investigation_id(value: str) -> bool:
    """True if ``value`` matches ``INV-`` + 12 lowercase hex chars."""
    return bool(_INVESTIGATION_ID_RE.fullmatch(value))
