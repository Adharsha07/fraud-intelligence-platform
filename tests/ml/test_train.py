"""Training (AC3) and retraining (AC5)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from fraudintel.config import Settings
from fraudintel.data.generator import GeneratorConfig, generate
from fraudintel.data.ingest import ingest_records
from fraudintel.domain.scoring import ModelMetrics
from fraudintel.errors import ValidationError
from fraudintel.ml import train as train_mod
from fraudintel.ml.features import FEATURE_COLUMNS
from fraudintel.ml.registry import ModelRegistry
from fraudintel.ml.train import best_f1_threshold, class_weights, should_promote, time_split, train
from fraudintel.storage.db import init_db
from fraudintel.storage.transactions_repo import TransactionsRepo


def _ingest(settings: Settings, n: int, seed: int, fraud_rate: float = 0.03) -> None:
    df = generate(GeneratorConfig(n_transactions=n, seed=seed, fraud_rate=fraud_rate))
    ingest_records(df.to_dict("records"), TransactionsRepo(init_db(settings)))


# ----------------------------------------------------------------------------- helpers


def test_time_split() -> None:
    assert time_split(100, 0.2) == 80
    assert time_split(2, 0.2) == 1
    with pytest.raises(ValidationError):
        time_split(1, 0.2)


def test_class_weights() -> None:
    w = class_weights(np.array([0, 0, 0, 1]))
    assert w.tolist() == [1.0, 1.0, 1.0, 3.0]


def test_best_f1_threshold() -> None:
    y = np.array([0, 0, 0, 1, 1])
    p = np.array([0.1, 0.2, 0.35, 0.4, 0.9])
    assert best_f1_threshold(y, p) == pytest.approx(0.4)
    assert best_f1_threshold(np.zeros(3), np.array([0.1, 0.2, 0.3])) == 0.5


def test_should_promote(trained_env: SimpleNamespace) -> None:
    cur: ModelMetrics = trained_env.metrics
    worse = cur.model_copy(update={"pr_auc": cur.pr_auc - 0.05})
    within = cur.model_copy(update={"pr_auc": cur.pr_auc - 0.005})
    assert should_promote(worse, cur, "always", 0.01)
    assert should_promote(worse, None, "if_better", 0.01)
    assert not should_promote(worse, cur, "if_better", 0.01)
    assert should_promote(within, cur, "if_better", 0.01)


# ----------------------------------------------------------------------------- AC3


def test_trained_env_metrics(trained_env: SimpleNamespace) -> None:
    m: ModelMetrics = trained_env.metrics
    reg: ModelRegistry = trained_env.registry
    assert m.model_version == "v1" and reg.current_version() == "v1"
    assert m.backend == "sklearn"
    assert m.n_train + m.n_test == 3000 and m.n_test == 600
    assert m.roc_auc >= 0.80  # small set (architecture section 8)
    assert 0 < m.threshold < 1
    assert sum(map(sum, m.confusion_matrix)) == m.n_test
    assert set(m.feature_importance) == set(FEATURE_COLUMNS)
    vdir = Path(trained_env.settings.models_dir) / "v1"
    assert (vdir / "model.joblib").is_file() and (vdir / "metrics.json").is_file()
    assert ModelMetrics.model_validate_json((vdir / "metrics.json").read_text()) == m


@pytest.mark.slow
def test_default_20k_roc_auc(tmp_settings: Settings) -> None:
    _ingest(tmp_settings, 20_000, seed=42)
    m = train(tmp_settings, promote_policy="always")
    assert m.n_train + m.n_test == 20_000
    assert m.roc_auc >= 0.85, m.roc_auc  # AC3
    # T13: realistic difficulty - not a near-perfect separation.
    assert m.roc_auc < 0.995, m.roc_auc
    assert m.pr_auc < 0.97, m.pr_auc


def test_train_without_data_fails(tmp_settings: Settings) -> None:
    init_db(tmp_settings)
    with pytest.raises(ValidationError, match="no labelled transactions"):
        train(tmp_settings)


def test_train_single_class_fails(tmp_settings: Settings) -> None:
    _ingest(tmp_settings, 300, seed=1, fraud_rate=0.0)
    with pytest.raises(ValidationError, match="at least"):
        train(tmp_settings)
    assert ModelRegistry(tmp_settings.models_dir).current_version() is None


def test_unknown_policy(tmp_settings: Settings) -> None:
    with pytest.raises(ValidationError):
        train(tmp_settings, promote_policy="never")  # type: ignore[arg-type]


# ----------------------------------------------------------------------------- AC5


def test_retrain_creates_new_version_and_keeps_prior(
    tmp_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ingest(tmp_settings, 2000, seed=21, fraud_rate=0.05)
    m1 = train(tmp_settings, promote_policy="always")
    reg = ModelRegistry(tmp_settings.models_dir)
    assert reg.current_version() == "v1"

    m2 = train(tmp_settings, promote_policy="if_better")  # same data + seed -> same pr_auc -> promoted
    assert m2.model_version == "v2"
    assert m2.pr_auc == pytest.approx(m1.pr_auc)
    assert reg.current_version() == "v2"

    # A worse model under if_better is saved (metrics recorded) but not promoted.
    real_evaluate = train_mod.evaluate

    def worse(*args, **kwargs):
        out = real_evaluate(*args, **kwargs)
        out["pr_auc"] = m2.pr_auc - 0.2
        return out

    monkeypatch.setattr(train_mod, "evaluate", worse)
    m3 = train(tmp_settings, promote_policy="if_better")
    assert m3.model_version == "v3"
    assert reg.current_version() == "v2"
    versions = [m.model_version for m in reg.list_versions()]
    assert versions == ["v1", "v2", "v3"]
    for v in versions:
        assert (Path(tmp_settings.models_dir) / v / "model.joblib").is_file()
    assert reg.get_metrics("v3").pr_auc == pytest.approx(m2.pr_auc - 0.2)


# ----------------------------------------------------------------------------- fix cycle 1 (B1, B2, B16)


def test_time_split_moves_cut_to_next_timestamp_change() -> None:
    from datetime import UTC, datetime, timedelta

    t = [datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=s) for s in (0, 1, 2, 3, 3, 3, 4, 5, 6, 7)]
    assert time_split(10, 0.5) == 5
    assert time_split(10, 0.5, t) == 6  # rows 3..5 share a timestamp -> stay in train
    tail = [t[0]] * 7 + [t[1]] * 3  # tie runs to the end -> move back instead
    assert time_split(10, 0.2, tail) == 7
    same = [t[0]] * 10  # single timestamp -> plain cut
    assert time_split(10, 0.2, same) == 8
    assert time_split(10, 0.2, t[:5]) == 8  # length mismatch -> plain cut


def test_shipped_model_is_the_threshold_model(trained_env: SimpleNamespace) -> None:
    """B1: the threshold must be the best-F1 threshold of the *shipped* model on the validation slice."""
    from fraudintel.ml.train import VALIDATION_FRACTION, load_training_data

    data = load_training_data(list(TransactionsRepo(trained_env.db).all()))
    k = time_split(len(data.y), trained_env.settings.test_fraction, data.timestamps)
    kv = time_split(k, VALIDATION_FRACTION, data.timestamps[:k])
    backend, metrics = trained_env.registry.load(None)
    expected = best_f1_threshold(data.y[kv:k], backend.predict_proba(data.X.iloc[kv:k]))
    assert metrics.threshold == pytest.approx(round(expected, 6))


def test_if_better_compares_on_identical_rows(
    tmp_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B2: the current model is re-scored on the new test set; its stored pr_auc is ignored."""
    _ingest(tmp_settings, 2000, seed=21, fraud_rate=0.05)
    train(tmp_settings, promote_policy="always")
    reg = ModelRegistry(tmp_settings.models_dir)
    # Pretend v1 recorded a perfect PR-AUC on its (different) test set; a same-rows comparison ignores it.
    path = Path(tmp_settings.models_dir) / "v1" / "metrics.json"
    m1 = ModelMetrics.model_validate_json(path.read_text())
    path.write_text(m1.model_copy(update={"pr_auc": 1.0}).model_dump_json())
    seen: list[float] = []
    real = train_mod.should_promote

    def spy(new, current, policy, tol):  # type: ignore[no-untyped-def]
        seen.append(current.pr_auc)
        return real(new, current, policy, tol)

    monkeypatch.setattr(train_mod, "should_promote", spy)
    m2 = train(tmp_settings, promote_policy="if_better")
    assert seen and seen[0] == pytest.approx(m2.pr_auc)  # same data + seed -> identical model/rows
    assert reg.current_version() == "v2"


def test_if_better_treats_incompatible_current_as_missing(tmp_settings: Settings) -> None:
    _ingest(tmp_settings, 2000, seed=21, fraud_rate=0.05)
    train(tmp_settings, promote_policy="always")
    feats = Path(tmp_settings.models_dir) / "v1" / "features.json"
    info = json.loads(feats.read_text())
    info["feature_columns"] = ["something_else"]
    feats.write_text(json.dumps(info))
    m2 = train(tmp_settings, promote_policy="if_better")  # must not abort
    assert m2.model_version == "v2"
    assert ModelRegistry(tmp_settings.models_dir).current_version() == "v2"
