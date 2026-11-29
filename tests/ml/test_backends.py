"""Model backends: sklearn path works end-to-end; selection never fails when xgboost is unusable."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from fraudintel.errors import ConfigurationError
from fraudintel.ml import backends
from fraudintel.ml.backends import ModelBackend, SklearnBackend, backend_class, select_backend


@pytest.fixture(scope="module")
def toy() -> tuple[pd.DataFrame, np.ndarray]:
    rng = np.random.default_rng(0)
    X = pd.DataFrame(rng.normal(size=(400, 4)), columns=["a", "b", "c", "d"])
    y = ((X["a"] + 0.5 * X["b"] + rng.normal(scale=0.3, size=400)) > 1.0).astype(int).to_numpy()
    return X, y


def test_sklearn_fit_predict_shap_save_load(tmp_path: Path, toy: tuple[pd.DataFrame, np.ndarray]) -> None:
    X, y = toy
    b = SklearnBackend(seed=1, n_estimators=30)
    assert isinstance(b, ModelBackend)
    b.fit(X, y, np.where(y == 1, 3.0, 1.0))
    p = b.predict_proba(X)
    assert p.shape == (400,) and ((p >= 0) & (p <= 1)).all()
    sv, base = b.shap_values(X.iloc[:10])
    assert sv.shape == (10, 4) and isinstance(base, float)
    # SHAP additivity in log-odds space
    logit = np.log(p[:10] / (1 - p[:10]))
    assert np.allclose(sv.sum(axis=1) + base, logit, atol=1e-4)
    path = tmp_path / b.model_filename
    b.save(path)
    loaded = SklearnBackend.load(path)
    assert np.allclose(loaded.predict_proba(X), p)


def test_select_backend_sklearn_explicit() -> None:
    assert select_backend("sklearn") is SklearnBackend


def test_select_backend_falls_back_when_xgboost_unusable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backends, "xgboost_available", lambda: False)
    assert select_backend("auto") is SklearnBackend
    assert select_backend("xgboost") is SklearnBackend
    with pytest.raises(ConfigurationError):
        backend_class("xgboost")


def test_select_backend_rejects_unknown() -> None:
    with pytest.raises(ConfigurationError):
        select_backend("lightgbm")
    with pytest.raises(ConfigurationError):
        backend_class("nope")


def test_xgboost_available_is_bool() -> None:
    assert isinstance(backends.xgboost_available(), bool)
