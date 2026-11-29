from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from fraudintel.domain.scoring import ModelMetrics, RiskBand, ScoreResult, risk_band_for


@pytest.mark.parametrize(
    "p,band",
    [
        (0.0, RiskBand.LOW),
        (0.299, RiskBand.LOW),
        (0.30, RiskBand.MEDIUM),
        (0.699, RiskBand.MEDIUM),
        (0.70, RiskBand.HIGH),
        (1.0, RiskBand.HIGH),
    ],
)
def test_risk_band_boundaries(p: float, band: RiskBand) -> None:
    assert risk_band_for(p, 0.30, 0.70) is band


def test_score_result_json_round_trip(make_score_result) -> None:
    r = make_score_result(probability=0.42)
    assert r.risk_band is RiskBand.MEDIUM and r.flagged
    assert ScoreResult.model_validate_json(r.model_dump_json()) == r


def test_score_result_probability_bounds(make_score_result) -> None:
    with pytest.raises(ValidationError):
        make_score_result(probability=1.5)


def test_model_metrics_round_trip() -> None:
    m = ModelMetrics(
        model_version="v1",
        backend="sklearn",
        trained_at=datetime(2026, 1, 1, tzinfo=UTC),
        n_train=800,
        n_test=200,
        fraud_rate_train=0.03,
        fraud_rate_test=0.03,
        roc_auc=0.9,
        pr_auc=0.6,
        threshold=0.4,
        precision=0.7,
        recall=0.6,
        f1=0.65,
        confusion_matrix=[[190, 4], [2, 4]],
        feature_importance={"amount_log": 0.5},
        data_seed=42,
    )
    assert ModelMetrics.model_validate_json(m.model_dump_json()) == m
    with pytest.raises(ValidationError):
        ModelMetrics.model_validate({**m.model_dump(), "backend": "lightgbm"})
