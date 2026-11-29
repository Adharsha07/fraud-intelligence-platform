"""FraudScorer (AC4): probability in [0,1], risk band, >= 3 SHAP contributions; persistence; reload."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from fraudintel.config import Settings
from fraudintel.data.ingest import ingest_records
from fraudintel.domain.scoring import RiskBand, risk_band_for
from fraudintel.domain.transaction import Channel, MerchantCategory
from fraudintel.errors import ModelNotTrainedError, NotFoundError
from fraudintel.ml.features import FEATURE_COLUMNS
from fraudintel.ml.registry import ModelRegistry
from fraudintel.ml.scoring import FraudScorer
from fraudintel.storage.db import init_db
from fraudintel.storage.scores_repo import ScoresRepo
from fraudintel.storage.transactions_repo import TransactionsRepo


@pytest.fixture
def env(trained_env: SimpleNamespace, tmp_settings: Settings, small_dataset) -> SimpleNamespace:
    """Per-test DB holding ``small_dataset`` + the shared trained registry (writes stay isolated)."""
    db = init_db(tmp_settings)
    ingest_records(small_dataset.to_dict("records"), TransactionsRepo(db))
    return SimpleNamespace(settings=tmp_settings, db=db, registry=trained_env.registry)


@pytest.fixture
def scorer(env: SimpleNamespace) -> FraudScorer:
    return FraudScorer(env.settings, env.registry, TransactionsRepo(env.db))


def _check(result, settings: Settings) -> None:
    assert 0.0 <= result.probability <= 1.0
    assert result.risk_band == risk_band_for(
        result.probability, settings.risk_medium_threshold, settings.risk_high_threshold
    )
    assert result.flagged == (result.probability >= settings.risk_medium_threshold)
    contribs = result.top_contributions
    assert len(contribs) == settings.shap_top_k >= 3
    mags = [abs(c.contribution) for c in contribs]
    assert mags == sorted(mags, reverse=True)
    for c in contribs:
        assert c.feature in FEATURE_COLUMNS and c.description
        assert c.value == result.features[c.feature]
    assert list(result.features) == FEATURE_COLUMNS


def test_score_by_id_persists(scorer: FraudScorer, env: SimpleNamespace) -> None:
    txn_id = TransactionsRepo(env.db).ids()[1500]
    result = scorer.score_by_id(txn_id)
    _check(result, env.settings)
    assert result.model_version == "v1"
    latest = ScoresRepo(env.db).latest(txn_id)
    assert latest is not None and latest.probability == result.probability


def test_score_by_id_not_found(scorer: FraudScorer) -> None:
    with pytest.raises(NotFoundError):
        scorer.score_by_id("TXN-99999999")


def test_ad_hoc_obvious_fraud_scores_high(scorer: FraudScorer, env: SimpleNamespace) -> None:
    repo = TransactionsRepo(env.db)
    base = next(t for t in repo.all() if not t.is_fraud and t.timestamp.day > 20)
    hist = repo.history(base.customer_id, base.timestamp)
    assert hist
    fraud = base.model_copy(
        update={
            "transaction_id": "TXN-90000001",
            "timestamp": hist[-1].timestamp + timedelta(minutes=40),
            "amount": Decimal(str(round(float(base.amount) * 20, 2))),
            "device_id": "DEV-deadbeef",
            "merchant_id": "MER-00199",
            "merchant_category": MerchantCategory.CRYPTO,
            "channel": Channel.TRANSFER,
            "country": "NG" if base.country != "NG" else "BR",
            "latitude": 6.5244,
            "longitude": 3.3792,
            "is_fraud": None,
        }
    )
    result = scorer.score_transaction(fraud)
    _check(result, env.settings)
    assert result.risk_band is RiskBand.HIGH
    assert any(c.contribution > 0 for c in result.top_contributions)
    # ad-hoc scoring is not persisted
    assert ScoresRepo(env.db).latest("TXN-90000001") is None


def test_labels_do_not_affect_score(scorer: FraudScorer, env: SimpleNamespace) -> None:
    txn = TransactionsRepo(env.db).get(TransactionsRepo(env.db).ids()[2000])
    assert txn is not None
    a = scorer.score_transaction(txn.model_copy(update={"is_fraud": True}))
    b = scorer.score_transaction(txn.model_copy(update={"is_fraud": False, "fraud_pattern": None}))
    assert a.probability == b.probability


def test_score_all_matches_single(env: SimpleNamespace, scorer: FraudScorer) -> None:
    repo = TransactionsRepo(env.db)
    scores = ScoresRepo(env.db)
    n = scorer.score_all(batch_size=700)
    assert n == repo.count() == 3000
    assert scores.count_scored_transactions() == 3000
    for txn_id in repo.ids()[::500]:
        batch = scores.latest(txn_id)
        single = scorer.score_by_id(txn_id, persist=False)
        assert batch is not None
        assert batch.probability == pytest.approx(single.probability, abs=1e-12)
        assert batch.features == pytest.approx(single.features)
    flagged = repo.list(flagged=True, limit=5000)
    assert flagged and all(s is not None and s.flagged for _, s in flagged)
    # most flagged transactions are true fraud on this synthetic set
    precision = sum(bool(t.is_fraud) for t, _ in flagged) / len(flagged)
    assert precision > 0.5


def test_no_model_raises(tmp_settings: Settings, txn_repo: TransactionsRepo) -> None:
    with pytest.raises(ModelNotTrainedError):
        FraudScorer(tmp_settings, ModelRegistry(tmp_settings.models_dir), txn_repo)


def test_reload_picks_up_promoted_version(env: SimpleNamespace, tmp_path) -> None:
    import shutil

    src = env.registry.root
    root = tmp_path / "models"
    shutil.copytree(src, root)
    reg = ModelRegistry(root)
    backend, metrics = reg.load("v1")
    reg.save("v2", backend, metrics.model_copy(update={"model_version": "v2"}), list(FEATURE_COLUMNS))
    s = FraudScorer(env.settings, reg, TransactionsRepo(env.db))
    assert s.model_version == "v1"
    reg.promote("v2")
    s.reload()
    assert s.model_version == "v2"
    txn_id = TransactionsRepo(env.db).ids()[10]
    assert s.score_by_id(txn_id, persist=False).model_version == "v2"


def test_scoring_does_not_hold_lock_during_compute(scorer: FraudScorer, env: SimpleNamespace) -> None:
    """R6: predict_proba/SHAP run outside ``_lock`` so concurrent requests are not serialised."""
    import threading

    backend = scorer._backend
    real = backend.predict_proba
    acquired: list[bool] = []

    def probe(X):  # type: ignore[no-untyped-def]
        def other() -> None:
            ok = scorer._lock.acquire(timeout=2)
            acquired.append(ok)
            if ok:
                scorer._lock.release()

        t = threading.Thread(target=other)
        t.start()
        t.join()
        return real(X)

    backend.predict_proba = probe  # type: ignore[method-assign]
    try:
        txn = next(iter(TransactionsRepo(env.db).all()))
        scorer.score_transaction(txn)
    finally:
        del backend.predict_proba
    assert acquired == [True]


def test_concurrent_scoring_threads(scorer: FraudScorer, env: SimpleNamespace) -> None:
    from concurrent.futures import ThreadPoolExecutor

    txns = list(TransactionsRepo(env.db).all())[:40]
    serial = [scorer.score_transaction(t).probability for t in txns]
    with ThreadPoolExecutor(max_workers=4) as pool:
        parallel = list(pool.map(lambda t: scorer.score_transaction(t).probability, txns))
    assert parallel == serial
