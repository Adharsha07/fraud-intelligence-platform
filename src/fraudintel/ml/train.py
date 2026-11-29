"""Model training and evaluation (ARCHITECTURE.md sections 4.3 and 5.3, AC3 and AC5).

Pipeline for ``train(settings)``:

1. Read every ingested transaction from SQLite (ascending ``(timestamp, transaction_id)``) and build
   features with ``build_feature_frame`` (strictly prior history, the same core code used online).
2. Keep rows with a ground-truth label. **Time-based split**: the last ``settings.test_fraction`` of
   rows (by timestamp) is the test set. Cut points are moved forward to the next change in
   timestamp so rows sharing a timestamp never straddle a split (``time_split``).
3. Class weighting: positive rows get ``sample_weight = n_neg / n_pos``.
4. Model + decision threshold (one consistent model): the shipped model is fitted on the earlier
   80 % of the training period ("fit slice"), and the threshold that maximises F1 is chosen on that
   *same model's* predictions for the later 20 % ("validation slice"). The model is **not** refitted
   on 100 % afterwards, because a refit model has a different score distribution and the tuned
   threshold would no longer mean the same thing. If the validation slice cannot tune a threshold
   (it lacks a class, or the fit slice has < 2 rows of a class) the model is fitted on the whole
   training period and the default threshold 0.5 is used. ``ModelMetrics.n_train`` /
   ``fraud_rate_train`` describe the whole training period (fit + validation slices).
5. Evaluate on the test set (ROC-AUC, PR-AUC, P/R/F1 + confusion matrix at the threshold, mean
   ``|SHAP|`` feature importance), save a new registry version and promote it per ``promote_policy``.
   With ``if_better`` the *current* model is re-scored on the **same** test rows and the two PR-AUCs
   are compared like for like; if the current model cannot be loaded or uses different feature
   columns it is treated as missing (warning logged) and the new model is promoted.

Prior versions are never deleted (AC5).
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, confusion_matrix, precision_recall_curve, roc_auc_score

from fraudintel.config import Settings
from fraudintel.domain.scoring import ModelMetrics
from fraudintel.domain.transaction import Transaction
from fraudintel.errors import ValidationError
from fraudintel.ml.backends import ModelBackend, select_backend
from fraudintel.ml.features import FEATURE_COLUMNS, build_feature_frame
from fraudintel.ml.registry import ModelRegistry
from fraudintel.storage.db import Database
from fraudintel.storage.transactions_repo import TransactionsRepo

__all__ = [
    "PromotePolicy",
    "TrainingData",
    "best_f1_threshold",
    "class_weights",
    "evaluate",
    "load_training_data",
    "should_promote",
    "time_split",
    "train",
]

log = logging.getLogger(__name__)

PromotePolicy = Literal["always", "if_better"]

VALIDATION_FRACTION = 0.2
"""Share of the training period (its latest rows) used to choose the decision threshold."""
MIN_ROWS_PER_CLASS = 5
SHAP_IMPORTANCE_MAX_ROWS = 2000
DEFAULT_THRESHOLD = 0.5


@dataclass(frozen=True)
class TrainingData:
    X: pd.DataFrame
    """Features of labelled rows, ascending by time; index = transaction_id."""
    y: np.ndarray
    """0/1 labels aligned with ``X``."""
    timestamps: Sequence[datetime] | None = field(default=None)
    """Timestamps aligned with ``X`` (used to keep equal timestamps on one side of a split)."""


# ----------------------------------------------------------------------------- data


def load_training_data(txns: Sequence[Transaction]) -> TrainingData:
    """Features for all ``txns`` (unlabelled rows still count as history), labelled rows kept.

    ``txns`` must be sorted ascending by ``(timestamp, transaction_id)`` (``TransactionsRepo.all``)."""
    frame = build_feature_frame(txns)
    mask = np.array([t.is_fraud is not None for t in txns], dtype=bool)
    y = np.array([int(bool(t.is_fraud)) for t in txns if t.is_fraud is not None], dtype=int)
    X = frame.loc[mask] if len(frame) else frame
    timestamps = [t.timestamp for t in txns if t.is_fraud is not None]
    return TrainingData(X=X[FEATURE_COLUMNS], y=y, timestamps=timestamps)


def time_split(n: int, test_fraction: float, timestamps: Sequence[datetime] | None = None) -> int:
    """Index of the first test row: rows ``[0, k)`` train, ``[k, n)`` test (both non-empty if n >= 2).

    With ``timestamps`` (ascending, length ``n``) the cut is moved forward to the next change in
    timestamp, so equal timestamps stay on one side. If that would empty the test side, the cut moves
    back to the start of the tie group instead; if all rows share one timestamp the plain cut is kept."""
    if n < 2:
        raise ValidationError("need at least 2 labelled transactions to split")
    k = max(1, n - max(1, math.ceil(n * test_fraction)))
    if timestamps is None or len(timestamps) != n:
        return k
    j = k
    while j < n and timestamps[j] == timestamps[j - 1]:
        j += 1
    if j < n:
        return j
    j = k
    while j > 1 and timestamps[j] == timestamps[j - 1]:
        j -= 1
    return j if timestamps[j] != timestamps[j - 1] else k


def class_weights(y: np.ndarray) -> np.ndarray:
    """``n_neg / n_pos`` for positives, 1 for negatives."""
    y = np.asarray(y, dtype=int)
    n_pos = int(y.sum())
    n_neg = int(len(y) - n_pos)
    w_pos = n_neg / n_pos if n_pos else 1.0
    return np.where(y == 1, w_pos, 1.0).astype(float)


def _check_classes(y: np.ndarray, what: str) -> None:
    n_pos = int(np.sum(y))
    n_neg = int(len(y) - n_pos)
    if n_pos < MIN_ROWS_PER_CLASS or n_neg < MIN_ROWS_PER_CLASS:
        raise ValidationError(
            f"{what} needs at least {MIN_ROWS_PER_CLASS} fraud and {MIN_ROWS_PER_CLASS} legitimate "
            f"labelled transactions (got {n_pos} fraud, {n_neg} legitimate). Generate/ingest more data.",
            context={"n_pos": n_pos, "n_neg": n_neg},
        )


# ----------------------------------------------------------------------------- metrics


def best_f1_threshold(y_true: np.ndarray, proba: np.ndarray) -> float:
    """Probability threshold maximising F1 (ties -> the higher threshold). 0.5 if undefined."""
    y_true = np.asarray(y_true, dtype=int)
    if y_true.sum() == 0 or y_true.sum() == len(y_true):
        return DEFAULT_THRESHOLD
    precision, recall, thresholds = precision_recall_curve(y_true, proba)
    p, r = precision[:-1], recall[:-1]
    with np.errstate(divide="ignore", invalid="ignore"):
        f1 = np.where(p + r > 0, 2 * p * r / (p + r), 0.0)
    best = np.flatnonzero(f1 == f1.max())
    return float(thresholds[best[-1]])


def evaluate(backend: ModelBackend, X: pd.DataFrame, y: np.ndarray, threshold: float) -> dict[str, object]:
    """Test-set metrics: roc_auc, pr_auc, precision, recall, f1, confusion_matrix, feature_importance."""
    y = np.asarray(y, dtype=int)
    proba = backend.predict_proba(X)
    pred = (proba >= threshold).astype(int)
    tn, fp, fn, tp = (int(v) for v in confusion_matrix(y, pred, labels=[0, 1]).ravel())
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    sample = (
        X
        if len(X) <= SHAP_IMPORTANCE_MAX_ROWS
        else X.iloc[np.linspace(0, len(X) - 1, SHAP_IMPORTANCE_MAX_ROWS).astype(int)]
    )
    shap_matrix, _ = backend.shap_values(sample)
    importance = np.abs(shap_matrix).mean(axis=0)
    return {
        "roc_auc": float(roc_auc_score(y, proba)),
        "pr_auc": float(average_precision_score(y, proba)),
        "precision": float(precision),
        "recall": float(recall),
        "f1": float(f1),
        "confusion_matrix": [[tn, fp], [fn, tp]],
        "feature_importance": {c: round(float(v), 6) for c, v in zip(X.columns, importance, strict=True)},
    }


def should_promote(
    new: ModelMetrics, current: ModelMetrics | None, policy: PromotePolicy, tolerance: float
) -> bool:
    """``always`` -> True. ``if_better`` -> no current model, or ``new.pr_auc >= current.pr_auc - tolerance``."""
    if policy == "always" or current is None:
        return True
    if policy != "if_better":
        raise ValidationError(f"unknown promote policy {policy!r}")
    return new.pr_auc >= current.pr_auc - tolerance


# ----------------------------------------------------------------------------- train


def _fit(cls: type[ModelBackend], seed: int, X: pd.DataFrame, y: np.ndarray) -> ModelBackend:
    backend = cls(seed=seed)  # type: ignore[call-arg]
    backend.fit(X, y, class_weights(y))
    return backend


def _fit_with_threshold(
    cls: type[ModelBackend],
    seed: int,
    X_train: pd.DataFrame,
    y_train: np.ndarray,
    ts: Sequence[datetime] | None,
) -> tuple[ModelBackend, float]:
    """Fit on the first 80 % of the training period, tune the threshold on the last 20 % with the
    same model and return that model (see module docstring, step 4)."""
    kv = time_split(len(y_train), VALIDATION_FRACTION, ts)
    y_fit, y_val = y_train[:kv], y_train[kv:]
    if min(y_fit.sum(), len(y_fit) - y_fit.sum()) >= 2 and 0 < y_val.sum() < len(y_val):
        backend = _fit(cls, seed, X_train.iloc[:kv], y_fit)
        threshold = best_f1_threshold(y_val, backend.predict_proba(X_train.iloc[kv:]))
        return backend, threshold
    log.warning("validation slice lacks both classes; fitting on the full training period with threshold 0.5")
    return _fit(cls, seed, X_train, y_train), DEFAULT_THRESHOLD


def _current_on_same_rows(
    registry: ModelRegistry, X_test: pd.DataFrame, y_test: np.ndarray
) -> tuple[str | None, ModelMetrics | None]:
    """The current model's metrics with ``pr_auc`` recomputed on ``X_test`` (identical rows).

    Returns ``(current_version, None)`` - "treat as missing" - if it cannot be loaded, was trained on
    different feature columns or fails to predict; a warning is logged and training continues."""
    version = registry.current_version()
    if version is None:
        return None, None
    try:
        if registry.feature_columns(version) != list(FEATURE_COLUMNS):
            raise ValidationError("feature columns differ from the current feature set")
        backend, metrics = registry.load(version)
        pr_auc = float(average_precision_score(np.asarray(y_test, dtype=int), backend.predict_proba(X_test)))
    except Exception as exc:  # incompatible / unreadable model must not abort training (B4)
        log.warning(
            "current model unusable for comparison; treating it as missing",
            extra={"model_version": version, "error": type(exc).__name__},
        )
        return version, None
    return version, metrics.model_copy(update={"pr_auc": pr_auc})


def train(settings: Settings, *, promote_policy: PromotePolicy = "if_better") -> ModelMetrics:
    """Train a new model version from the ingested transactions; see module docstring.

    Returns the new version's ``ModelMetrics`` (whether or not it was promoted). Raises
    ``ValidationError`` if there is not enough labelled data of both classes. Version allocation,
    save and promotion run under the registry's cross-process lock.
    """
    if promote_policy not in ("always", "if_better"):
        raise ValidationError(f"unknown promote policy {promote_policy!r}")
    started = time.perf_counter()
    repo = TransactionsRepo(Database.from_settings(settings))
    txns = list(repo.all())
    data = load_training_data(txns)
    del txns
    n = len(data.y)
    if n == 0:
        raise ValidationError("no labelled transactions to train on; run 'generate' and 'ingest' first")

    ts = data.timestamps
    k = time_split(n, settings.test_fraction, ts)
    X_train, y_train = data.X.iloc[:k], data.y[:k]
    X_test, y_test = data.X.iloc[k:], data.y[k:]
    _check_classes(y_train, "training set")
    _check_classes(y_test, "test set")

    cls = select_backend(settings.model_backend)
    seed = settings.seed
    backend, threshold = _fit_with_threshold(cls, seed, X_train, y_train, None if ts is None else ts[:k])
    results = evaluate(backend, X_test, y_test, threshold)

    registry = ModelRegistry(settings.models_dir)
    if promote_policy == "if_better":
        current_version, current = _current_on_same_rows(registry, X_test, y_test)
    else:
        current_version, current = registry.current_version(), None
    with registry.lock():
        version = registry.next_version()
        metrics = ModelMetrics(
            model_version=version,
            backend=backend.name,
            trained_at=datetime.now(UTC),
            n_train=len(y_train),
            n_test=len(y_test),
            fraud_rate_train=round(float(y_train.mean()), 6),
            fraud_rate_test=round(float(y_test.mean()), 6),
            threshold=round(float(threshold), 6),
            data_seed=seed,
            **results,  # type: ignore[arg-type]
        )
        registry.save(version, backend, metrics, list(FEATURE_COLUMNS))
        promoted = should_promote(metrics, current, promote_policy, settings.promote_tolerance)
        if promoted and promote_policy == "if_better" and registry.current_version() != current_version:
            # Another process promoted a model while we were training; it was not compared here.
            log.warning(
                "current model changed during training; not promoting", extra={"model_version": version}
            )
            promoted = False
        if promoted:
            registry.promote(version)
    log.info(
        "model trained",
        extra={
            "model_version": version,
            "backend": backend.name,
            "roc_auc": round(metrics.roc_auc, 4),
            "pr_auc": round(metrics.pr_auc, 4),
            "current_pr_auc_same_rows": None if current is None else round(current.pr_auc, 4),
            "promoted": promoted,
            "current": version if promoted else current_version,
            "seconds": round(time.perf_counter() - started, 1),
        },
    )
    return metrics
