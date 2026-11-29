"""Fraud scoring with SHAP explanations (ARCHITECTURE.md sections 4.2 and 4.3, AC4).

``FraudScorer`` loads the *current* registry version once (``reload()`` picks up a newly promoted
one), computes features from the customer's stored history strictly before the transaction, and
returns a ``ScoreResult`` with probability, risk band, flag and the top-k SHAP contributions (log
odds, sorted by ``|contribution|``) with human-readable descriptions.

Thread-safe and concurrent: ``_lock`` is held only to read or swap the ``(backend, metrics)``
reference (``reload()`` swaps it atomically). Prediction and SHAP run *outside* the lock on the
reference captured at the start of the call, so concurrent requests score in parallel and a request
racing a ``reload()`` consistently uses one model version end to end. Lazy SHAP explainer creation is
guarded separately inside the backend (double-checked lock); fitted models are only read here.
"""

from __future__ import annotations

import logging
import math
import threading
from datetime import UTC, datetime

import numpy as np
import pandas as pd

from fraudintel.config import Settings
from fraudintel.domain.scoring import ModelMetrics, ScoreResult, ShapContribution, risk_band_for
from fraudintel.domain.transaction import Transaction
from fraudintel.errors import ConfigurationError, NotFoundError
from fraudintel.ml.backends import ModelBackend
from fraudintel.ml.features import (
    FEATURE_COLUMNS,
    HISTORY_LIMIT,
    build_feature_frame,
    build_features,
    describe_feature,
)
from fraudintel.ml.registry import ModelRegistry
from fraudintel.storage.scores_repo import ScoresRepo
from fraudintel.storage.transactions_repo import TransactionsRepo

__all__ = ["FraudScorer", "describe_contribution"]

log = logging.getLogger(__name__)


def describe_contribution(feature: str, value: float, contribution: float) -> str:
    """Feature sentence plus direction, e.g. "Transaction from a device never seen ... (raises risk)"."""
    direction = "raises risk" if contribution > 0 else "lowers risk" if contribution < 0 else "neutral"
    return f"{describe_feature(feature, value)} ({direction})"


def _finite(x: float) -> float:
    x = float(x)
    return x if math.isfinite(x) else 0.0


class FraudScorer:
    """Scores transactions with the current promoted model."""

    def __init__(self, settings: Settings, registry: ModelRegistry, txn_repo: TransactionsRepo) -> None:
        self.settings = settings
        self.registry = registry
        self.txn_repo = txn_repo
        self.scores_repo = ScoresRepo(txn_repo.source)
        self._lock = threading.RLock()
        self._backend: ModelBackend
        self._metrics: ModelMetrics
        self.reload()

    # ------------------------------------------------------------------ model
    def reload(self) -> None:
        """Load the registry's current version (raises ``ModelNotTrainedError`` if none)."""
        backend, metrics = self.registry.load(None)
        columns = self.registry.feature_columns(metrics.model_version)
        if columns != FEATURE_COLUMNS:
            raise ConfigurationError(
                f"model {metrics.model_version} was trained with different feature columns; retrain it"
            )
        with self._lock:
            self._backend, self._metrics = backend, metrics
        log.info(
            "scorer loaded model", extra={"model_version": metrics.model_version, "backend": backend.name}
        )

    @property
    def model_version(self) -> str:
        with self._lock:
            return self._metrics.model_version

    @property
    def metrics(self) -> ModelMetrics:
        with self._lock:
            return self._metrics

    # ------------------------------------------------------------------ core
    def _score_frame(self, X: pd.DataFrame) -> list[ScoreResult]:
        with self._lock:  # snapshot the reference only; compute without holding the lock
            backend, version = self._backend, self._metrics.model_version
        proba = np.clip(backend.predict_proba(X), 0.0, 1.0)
        shap_matrix, base_value = backend.shap_values(X)
        s = self.settings
        k = min(s.shap_top_k, len(FEATURE_COLUMNS))
        now = datetime.now(UTC)
        out: list[ScoreResult] = []
        for i, txn_id in enumerate(X.index):
            values = X.iloc[i].to_numpy(dtype=float)
            contrib = shap_matrix[i]
            # stable sort: ties keep FEATURE_COLUMNS order (deterministic)
            order = sorted(range(len(FEATURE_COLUMNS)), key=lambda j, c=contrib: -abs(c[j]))[:k]
            p = _finite(proba[i])
            band = risk_band_for(p, s.risk_medium_threshold, s.risk_high_threshold)
            out.append(
                ScoreResult(
                    transaction_id=str(txn_id),
                    probability=p,
                    risk_band=band,
                    flagged=p >= s.risk_medium_threshold,
                    model_version=version,
                    base_value=_finite(base_value),
                    top_contributions=[
                        ShapContribution(
                            feature=FEATURE_COLUMNS[j],
                            value=_finite(values[j]),
                            contribution=_finite(contrib[j]),
                            description=describe_contribution(FEATURE_COLUMNS[j], values[j], contrib[j]),
                        )
                        for j in order
                    ],
                    features={c: _finite(v) for c, v in zip(FEATURE_COLUMNS, values, strict=True)},
                    scored_at=now,
                )
            )
        return out

    # ------------------------------------------------------------------ public API
    def score_transaction(self, txn: Transaction, *, persist: bool = False) -> ScoreResult:
        """Score one transaction using its customer's stored history strictly before it.

        Labels on ``txn`` are never used. ``persist=True`` stores the result (the transaction must be
        ingested, else ``NotFoundError``)."""
        history = self.txn_repo.history(txn.customer_id, txn.timestamp, limit=HISTORY_LIMIT)
        features = build_features(txn, history)
        X = pd.DataFrame(
            [features], columns=FEATURE_COLUMNS, index=pd.Index([txn.transaction_id]), dtype="float64"
        )
        result = self._score_frame(X)[0]
        if persist:
            self.scores_repo.add(result)
        return result

    def score_by_id(self, transaction_id: str, *, persist: bool = True) -> ScoreResult:
        """Score a stored transaction. Raises ``NotFoundError`` if it does not exist."""
        txn = self.txn_repo.get(transaction_id)
        if txn is None:
            raise NotFoundError(
                f"transaction {transaction_id} not found", context={"transaction_id": transaction_id}
            )
        return self.score_transaction(txn, persist=persist)

    def score_all(self, *, batch_size: int = 1000) -> int:
        """Score every stored transaction with the current model and persist; returns the count.

        Features are built in one pass over all transactions (identical to per-transaction
        ``build_features`` with repo history - tested), then predicted/explained in batches."""
        batch_size = max(1, int(batch_size))
        txns = list(self.txn_repo.all())
        if not txns:
            return 0
        X = build_feature_frame(txns)[FEATURE_COLUMNS]
        del txns
        total = 0
        for start in range(0, len(X), batch_size):
            results = self._score_frame(X.iloc[start : start + batch_size])
            total += self.scores_repo.add_many(results)
        log.info("score-all complete", extra={"scored": total, "model_version": self.model_version})
        return total
