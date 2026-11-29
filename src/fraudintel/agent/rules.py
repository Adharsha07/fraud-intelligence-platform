"""Deterministic pattern hints and the recommendation matrix (ARCHITECTURE.md 6.3, ADR-008).

The LLM never chooses the action. ``recommend`` is a pure function of the score, the suspected
patterns and the transaction amount, which bounds the effect of hallucination or prompt injection.

Matrix:

* LOW    -> CLEAR, or MONITOR if any pattern hint fired.
* MEDIUM -> STEP_UP_AUTH.
* HIGH   -> BLOCK_AND_CONTACT, or ESCALATE_COMPLIANCE when the amount is at least
  ``sar_amount_threshold`` or the patterns include high_risk_merchant / account_takeover.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from fraudintel.domain.investigation import Evidence, Recommendation, RecommendedAction
from fraudintel.domain.scoring import RiskBand, ScoreResult
from fraudintel.domain.transaction import FraudPattern

__all__ = [
    "ACTION_POLICY_QUERY",
    "ACTION_QUERIES",
    "ACTION_SOURCES",
    "ESCALATION_PATTERNS",
    "FEATURE_PATTERNS",
    "PATTERN_MIN_CONTRIBUTION",
    "PATTERN_QUERIES",
    "PATTERN_SOURCES",
    "choose_action",
    "pattern_hints",
    "recommend",
]

PATTERN_MIN_CONTRIBUTION = 0.1
"""Minimum SHAP contribution (log-odds) for a feature to count as a pattern hint. Small positive
contributions on low-risk transactions are noise and must not turn CLEAR into MONITOR."""

FEATURE_PATTERNS: dict[str, FraudPattern] = {
    "is_new_device": FraudPattern.ACCOUNT_TAKEOVER,
    "is_foreign_country": FraudPattern.ACCOUNT_TAKEOVER,
    "small_txn_count_1h": FraudPattern.CARD_TESTING,
    "txn_count_1h": FraudPattern.CARD_TESTING,
    "geo_speed_kmh": FraudPattern.GEO_VELOCITY,
    "geo_distance_km_from_last": FraudPattern.GEO_VELOCITY,
    "merchant_category_risk": FraudPattern.HIGH_RISK_MERCHANT,
    "amount_zscore_customer": FraudPattern.AMOUNT_SPIKE,
    "amount_ratio_customer_median": FraudPattern.AMOUNT_SPIKE,
}

PATTERN_QUERIES: dict[FraudPattern, str] = {
    FraudPattern.ACCOUNT_TAKEOVER: "account takeover new device foreign country",
    FraudPattern.CARD_TESTING: "card testing many small transactions burst",
    FraudPattern.GEO_VELOCITY: "geo velocity impossible travel",
    FraudPattern.HIGH_RISK_MERCHANT: "high risk merchant category",
    FraudPattern.AMOUNT_SPIKE: "amount anomaly spending spike",
}

PATTERN_SOURCES: dict[FraudPattern, str] = {
    FraudPattern.ACCOUNT_TAKEOVER: "account_takeover_policy.md",
    FraudPattern.CARD_TESTING: "card_testing_policy.md",
    FraudPattern.GEO_VELOCITY: "geo_velocity_policy.md",
    FraudPattern.HIGH_RISK_MERCHANT: "high_risk_merchant_policy.md",
    FraudPattern.AMOUNT_SPIKE: "amount_anomaly_policy.md",
}

ACTION_SOURCES: dict[RecommendedAction, tuple[str, ...]] = {
    RecommendedAction.CLEAR: (),
    RecommendedAction.MONITOR: (),
    RecommendedAction.STEP_UP_AUTH: ("customer_contact_step_up_policy.md",),
    RecommendedAction.BLOCK_AND_CONTACT: ("customer_contact_step_up_policy.md",),
    RecommendedAction.ESCALATE_COMPLIANCE: ("escalation_and_sar_policy.md",),
}

ACTION_POLICY_QUERY = "escalation and customer contact procedure step-up authentication"

ACTION_QUERIES: dict[RecommendedAction, str] = {
    RecommendedAction.CLEAR: ACTION_POLICY_QUERY,
    RecommendedAction.MONITOR: ACTION_POLICY_QUERY,
    RecommendedAction.STEP_UP_AUTH: "step-up authentication customer contact procedure",
    RecommendedAction.BLOCK_AND_CONTACT: "block card and contact customer procedure",
    RecommendedAction.ESCALATE_COMPLIANCE: "escalation suspicious activity report SAR compliance triggers",
}

ESCALATION_PATTERNS = frozenset({FraudPattern.HIGH_RISK_MERCHANT, FraudPattern.ACCOUNT_TAKEOVER})


def pattern_hints(
    score: ScoreResult, *, min_contribution: float = PATTERN_MIN_CONTRIBUTION
) -> list[FraudPattern]:
    """Map the top positive SHAP drivers to fraud patterns, strongest first, without duplicates."""
    out: list[FraudPattern] = []
    ranked = sorted(score.top_contributions, key=lambda c: -c.contribution)
    for contrib in ranked:
        if contrib.contribution < min_contribution:
            break
        pattern = FEATURE_PATTERNS.get(contrib.feature)
        if pattern is not None and pattern not in out:
            out.append(pattern)
    return out


def _amount(txn: Any) -> Decimal:
    raw = txn.get("amount") if isinstance(txn, dict) else getattr(txn, "amount", None)
    try:
        return Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(0)


def _choose_action(
    band: RiskBand, patterns: Sequence[FraudPattern], amount: Decimal, sar_threshold: float
) -> tuple[RecommendedAction, str]:
    if band is RiskBand.LOW:
        if patterns:
            return RecommendedAction.MONITOR, "low risk band with at least one fraud-pattern signal"
        return RecommendedAction.CLEAR, "low risk band with no fraud-pattern signal"
    if band is RiskBand.MEDIUM:
        return RecommendedAction.STEP_UP_AUTH, "medium risk band requires step-up authentication"
    reasons: list[str] = []
    if amount >= Decimal(str(sar_threshold)):
        reasons.append(f"amount {amount:,.2f} is at or above the escalation threshold {sar_threshold:,.2f}")
    hits = [p for p in patterns if p in ESCALATION_PATTERNS]
    if hits:
        reasons.append(
            "pattern " + ", ".join(p.value.replace("_", " ") for p in hits) + " requires escalation"
        )
    if reasons:
        return RecommendedAction.ESCALATE_COMPLIANCE, "high risk band and " + "; ".join(reasons)
    return RecommendedAction.BLOCK_AND_CONTACT, "high risk band: block the card and contact the customer"


def choose_action(
    score: ScoreResult,
    patterns: Iterable[FraudPattern | str],
    txn: Any,
    *,
    sar_amount_threshold: float = 10_000.0,
) -> RecommendedAction:
    """The deterministic action only (no evidence needed). Same matrix as ``recommend``."""
    pats = [FraudPattern(p) for p in patterns]
    return _choose_action(score.risk_band, pats, _amount(txn), sar_amount_threshold)[0]


def recommend(
    score: ScoreResult,
    patterns: Iterable[FraudPattern | str],
    txn: Any,
    evidence: Sequence[Evidence] = (),
    *,
    sar_amount_threshold: float = 10_000.0,
) -> Recommendation:
    """Deterministic recommendation. ``txn`` is a ``Transaction`` or its JSON dict.

    The rationale cites the evidence chunks whose source matches a suspected pattern or the policy
    that governs the chosen action; nothing from the evidence text influences the action.
    """
    pats = [FraudPattern(p) for p in patterns]
    action, reason = _choose_action(score.risk_band, pats, _amount(txn), sar_amount_threshold)
    relevant = {PATTERN_SOURCES[p] for p in pats} | set(ACTION_SOURCES[action])
    cited = list(dict.fromkeys(e.chunk_id for e in evidence if e.source in relevant))

    parts = [
        f"Model probability {score.probability:.2f} ({score.risk_band.value} band, model {score.model_version}).",
        f"Rule: {reason}.",
    ]
    if pats:
        parts.append("Suspected patterns: " + ", ".join(p.value.replace("_", " ") for p in pats) + ".")
    if cited:
        parts.append("Policy references: " + ", ".join(cited) + ".")
    elif evidence:
        parts.append("No retrieved policy chunk matched the suspected patterns or the action policy.")
    else:
        parts.append("No policy evidence indexed or retrieved.")
    parts.append("Requires analyst approval before any action is taken.")
    return Recommendation(
        action=action, rationale=" ".join(parts), suspected_patterns=pats, cited_chunk_ids=cited
    )
