"""Shared domain models (pydantic v2).

Re-exports the transaction and scoring models. Investigation models live in
``fraudintel.domain.investigation`` (import them from there).
"""

from fraudintel.domain.scoring import ModelMetrics, RiskBand, ScoreResult, ShapContribution, risk_band_for
from fraudintel.domain.transaction import (
    SUPPORTED_CURRENCIES,
    Channel,
    FraudPattern,
    MerchantCategory,
    Transaction,
)

__all__ = [
    "SUPPORTED_CURRENCIES",
    "Channel",
    "FraudPattern",
    "MerchantCategory",
    "ModelMetrics",
    "RiskBand",
    "ScoreResult",
    "ShapContribution",
    "Transaction",
    "risk_band_for",
]
