"""Model backends behind one protocol (ARCHITECTURE.md section 4.3, ADR-004).

* ``SklearnBackend`` - ``GradientBoostingClassifier``; the default and guaranteed path.
* ``XGBoostBackend`` - only used when ``xgboost`` imports **and** can train a tiny model (on macOS
  it needs libomp, which is deliberately not installed). Otherwise ``select_backend`` falls back
  to sklearn with a warning - it never raises because xgboost is missing.

Both explain with ``shap.TreeExplainer`` (log-odds contributions). Model files are only ever loaded
from the trusted model registry directory, never from user input.
"""

from __future__ import annotations

import functools
import json
import logging
import threading
import warnings
from pathlib import Path
from typing import Any, ClassVar, Literal, Protocol, runtime_checkable

import joblib
import numpy as np
import pandas as pd

from fraudintel.errors import ConfigurationError

__all__ = [
    "BackendName",
    "ModelBackend",
    "SklearnBackend",
    "XGBoostBackend",
    "backend_class",
    "select_backend",
    "xgboost_available",
]

log = logging.getLogger(__name__)

BackendName = Literal["xgboost", "sklearn"]


@runtime_checkable
class ModelBackend(Protocol):
    name: ClassVar[BackendName]
    model_filename: ClassVar[str]

    def fit(self, X: pd.DataFrame, y: np.ndarray, sample_weight: np.ndarray | None = None) -> None: ...

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray: ...

    def shap_values(self, X: pd.DataFrame) -> tuple[np.ndarray, float]: ...

    def save(self, path: Path) -> None: ...

    @classmethod
    def load(cls, path: Path) -> ModelBackend: ...


def _as_2d_shap(values: Any, n_features: int) -> np.ndarray:
    arr = values.values if hasattr(values, "values") and not isinstance(values, np.ndarray) else values
    if isinstance(arr, list):  # older shap: one array per class
        arr = arr[-1]
    arr = np.asarray(arr, dtype=float)
    if arr.ndim == 3:  # (n, features, classes)
        arr = arr[..., -1]
    if arr.ndim == 1:
        arr = arr.reshape(1, -1)
    if arr.shape[1] != n_features:
        raise RuntimeError(f"unexpected SHAP shape {arr.shape}")
    return arr


# Guards lazy creation of SHAP explainers (double-checked) so concurrent scorers never build two at
# once. Module-level because ``load()`` bypasses ``__init__``. Computing SHAP values / probabilities
# on an existing fitted model is read-only and runs without this lock.
_EXPLAINER_LOCK = threading.Lock()


def _tree_explainer(backend: Any) -> Any:
    explainer = backend._explainer
    if explainer is None:
        with _EXPLAINER_LOCK:
            explainer = backend._explainer
            if explainer is None:
                import shap

                explainer = shap.TreeExplainer(backend.model)
                backend._explainer = explainer
    return explainer


def _scalar_base(expected: Any) -> float:
    arr = np.atleast_1d(np.asarray(expected, dtype=float))
    return float(arr[-1])


class SklearnBackend:
    """sklearn ``GradientBoostingClassifier`` (defaults per ARCHITECTURE.md section 5.3)."""

    name: ClassVar[BackendName] = "sklearn"
    model_filename: ClassVar[str] = "model.joblib"

    def __init__(self, *, seed: int = 42, **params: Any) -> None:
        from sklearn.ensemble import GradientBoostingClassifier

        defaults: dict[str, Any] = {
            "n_estimators": 200,
            "max_depth": 3,
            "learning_rate": 0.1,
            "subsample": 0.8,
            "random_state": seed,
        }
        defaults.update(params)
        self.model = GradientBoostingClassifier(**defaults)
        self._explainer: Any = None

    def fit(self, X: pd.DataFrame, y: np.ndarray, sample_weight: np.ndarray | None = None) -> None:
        self.model.fit(X, np.asarray(y, dtype=int), sample_weight=sample_weight)
        self._explainer = None

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        return np.asarray(self.model.predict_proba(X)[:, 1], dtype=float)

    def _get_explainer(self) -> Any:
        return _tree_explainer(self)

    def shap_values(self, X: pd.DataFrame) -> tuple[np.ndarray, float]:
        explainer = self._get_explainer()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            values = explainer.shap_values(X)
        return _as_2d_shap(values, X.shape[1]), _scalar_base(explainer.expected_value)

    def save(self, path: Path) -> None:
        joblib.dump(self.model, Path(path))

    @classmethod
    def load(cls, path: Path) -> SklearnBackend:
        obj = cls.__new__(cls)
        obj.model = joblib.load(Path(path))  # trusted registry dir only
        obj._explainer = None
        return obj


class XGBoostBackend:
    """``xgboost.XGBClassifier`` (optional; requires a working xgboost + libomp)."""

    name: ClassVar[BackendName] = "xgboost"
    model_filename: ClassVar[str] = "model.json"

    def __init__(self, *, seed: int = 42, **params: Any) -> None:
        import xgboost as xgb

        defaults: dict[str, Any] = {
            "n_estimators": 300,
            "max_depth": 4,
            "learning_rate": 0.08,
            "subsample": 0.8,
            "colsample_bytree": 0.9,
            "random_state": seed,
            "n_jobs": 2,
            "eval_metric": "aucpr",
            "tree_method": "hist",
        }
        defaults.update(params)
        self.model = xgb.XGBClassifier(**defaults)
        self._explainer: Any = None

    def fit(self, X: pd.DataFrame, y: np.ndarray, sample_weight: np.ndarray | None = None) -> None:
        self.model.fit(X, np.asarray(y, dtype=int), sample_weight=sample_weight)
        self._explainer = None

    def predict_proba(self, X: pd.DataFrame) -> np.ndarray:
        return np.asarray(self.model.predict_proba(X)[:, 1], dtype=float)

    def shap_values(self, X: pd.DataFrame) -> tuple[np.ndarray, float]:
        explainer = _tree_explainer(self)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            values = explainer.shap_values(X)
        return _as_2d_shap(values, X.shape[1]), _scalar_base(explainer.expected_value)

    def save(self, path: Path) -> None:
        self.model.save_model(str(path))

    @classmethod
    def load(cls, path: Path) -> XGBoostBackend:
        import xgboost as xgb

        obj = cls.__new__(cls)
        obj.model = xgb.XGBClassifier()
        obj.model.load_model(str(path))
        obj._explainer = None
        return obj


@functools.cache
def xgboost_available() -> bool:
    """True only if xgboost imports *and* trains a tiny model (libomp present). Cached."""
    try:
        import xgboost as xgb

        X = np.array([[0.0], [1.0], [0.0], [1.0]])
        xgb.XGBClassifier(n_estimators=2, max_depth=1, n_jobs=1).fit(X, np.array([0, 1, 0, 1]))
        return True
    except Exception as exc:  # ImportError, XGBoostError (libomp missing), ...
        log.info("xgboost backend unavailable (%s); using sklearn", type(exc).__name__)
        return False


_BACKENDS: dict[str, type[Any]] = {"sklearn": SklearnBackend, "xgboost": XGBoostBackend}


def backend_class(name: str) -> type[ModelBackend]:
    """Class for a stored backend name (used by the registry when loading)."""
    try:
        cls = _BACKENDS[name]
    except KeyError as exc:
        raise ConfigurationError(f"unknown model backend {name!r}") from exc
    if name == "xgboost" and not xgboost_available():
        raise ConfigurationError("model was trained with xgboost, which is not usable in this environment")
    return cls


def select_backend(preference: Literal["auto", "xgboost", "sklearn"] | str = "auto") -> type[ModelBackend]:
    """``sklearn`` -> sklearn. ``auto``/``xgboost`` -> xgboost if usable, else sklearn (warned for an
    explicit ``xgboost`` request). Never fails because xgboost/libomp is missing."""
    pref = str(preference).lower()
    if pref == "sklearn":
        return SklearnBackend
    if pref not in ("auto", "xgboost"):
        raise ConfigurationError(f"unknown model backend preference {preference!r}")
    if xgboost_available():
        return XGBoostBackend
    if pref == "xgboost":
        log.warning("FRAUDINTEL_MODEL_BACKEND=xgboost but xgboost is not usable; falling back to sklearn")
    return SklearnBackend


def describe_backend(cls: type[ModelBackend]) -> str:
    return json.dumps({"name": cls.name, "file": cls.model_filename})
