"""Scoring domain models (ARCHITECTURE.md section 4.2)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from fraudintel.domain.transaction import to_utc

__all__ = [
    "ModelMetrics",
    "RiskBand",
    "ScoreResult",
    "ShapContribution",
    "risk_band_for",
]

_MODEL_CONFIG = ConfigDict(frozen=False, extra="forbid", protected_namespaces=())


class RiskBand(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


def risk_band_for(probability: float, medium_threshold: float, high_threshold: float) -> RiskBand:
    """``p < medium`` -> LOW; ``p < high`` -> MEDIUM; else HIGH."""
    if probability < medium_threshold:
        return RiskBand.LOW
    if probability < high_threshold:
        return RiskBand.MEDIUM
    return RiskBand.HIGH


class ShapContribution(BaseModel):
    model_config = _MODEL_CONFIG

    feature: str
    """Column name from ``ml.features.FEATURE_COLUMNS``."""
    value: float
    """The feature value for this transaction."""
    contribution: float
    """SHAP value in log-odds; positive increases fraud risk."""
    description: str
    """Human-readable, e.g. "Amount is 7.3σ above customer mean"."""


class ScoreResult(BaseModel):
    model_config = _MODEL_CONFIG

    transaction_id: str
    probability: float = Field(ge=0, le=1)
    risk_band: RiskBand
    flagged: bool
    """``probability >= settings.risk_medium_threshold``."""
    model_version: str
    """e.g. ``"v3"``."""
    base_value: float
    """SHAP expected value (log-odds)."""
    top_contributions: list[ShapContribution]
    """Sorted by ``|contribution|`` desc; length ``settings.shap_top_k`` (default 5, min 3)."""
    features: dict[str, float]
    scored_at: datetime

    @field_validator("scored_at")
    @classmethod
    def _scored_at_utc(cls, value: datetime) -> datetime:
        return to_utc(value)


class ModelMetrics(BaseModel):
    model_config = _MODEL_CONFIG

    model_version: str
    backend: Literal["xgboost", "sklearn"]
    trained_at: datetime
    n_train: int = Field(ge=0)
    n_test: int = Field(ge=0)
    fraud_rate_train: float
    fraud_rate_test: float
    roc_auc: float
    pr_auc: float
    threshold: float
    precision: float
    recall: float
    f1: float
    confusion_matrix: list[list[int]]
    """``[[tn, fp], [fn, tp]]``."""
    feature_importance: dict[str, float]
    """Mean ``|SHAP|`` on the test set."""
    data_seed: int | None = None

    @field_validator("trained_at")
    @classmethod
    def _trained_at_utc(cls, value: datetime) -> datetime:
        return to_utc(value)
