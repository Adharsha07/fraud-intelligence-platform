"""Feature engineering: batch == online (no train/serve skew), no look-ahead, expected values."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from fraudintel.data.ingest import validate_records
from fraudintel.domain.transaction import Channel, MerchantCategory, Transaction
from fraudintel.ml.features import (
    FEATURE_COLUMNS,
    FEATURE_LABELS,
    SECS_CAP,
    build_feature_frame,
    build_features,
    describe_feature,
    haversine_km,
)
from fraudintel.storage.transactions_repo import TransactionsRepo


@pytest.fixture(scope="module")
def dataset_txns(small_dataset: pd.DataFrame) -> list[Transaction]:
    valid, rejected = validate_records(small_dataset.to_dict("records"))
    assert not rejected
    return valid


def test_feature_columns_fixed() -> None:
    assert len(FEATURE_COLUMNS) == 24 == len(set(FEATURE_COLUMNS))
    assert FEATURE_COLUMNS[0] == "amount_log" and FEATURE_COLUMNS[-1] == "n_prior_txns"
    assert set(FEATURE_LABELS) == set(FEATURE_COLUMNS)


def test_first_transaction_defaults(make_transaction: Callable[..., Transaction]) -> None:
    f = build_features(make_transaction(), [])
    assert list(f) == FEATURE_COLUMNS
    assert f["n_prior_txns"] == 0
    assert f["is_new_device"] == 1 and f["is_new_merchant"] == 1
    assert f["secs_since_last_txn"] == SECS_CAP
    assert f["amount_ratio_customer_median"] == 1.0
    assert f["channel_card_present"] == 1 and f["channel_ecommerce"] == 0


def test_history_dependent_values(make_transaction: Callable[..., Transaction]) -> None:
    hist = [make_transaction(amount=Decimal("10.00")) for _ in range(3)]  # NY, minutes 1..3
    t = make_transaction(
        amount=Decimal("1000.00"),
        timestamp=hist[-1].timestamp + timedelta(minutes=30),
        latitude=51.5074,
        longitude=-0.1278,
        country="GB",
        device_id="DEV-ffffffff",
        merchant_id="MER-00099",
        merchant_category=MerchantCategory.CRYPTO,
        channel=Channel.TRANSFER,
    )
    f = build_features(t, hist)
    assert f["n_prior_txns"] == 3
    assert f["txn_count_1h"] == 3 and f["txn_count_24h"] == 3
    assert f["amount_sum_24h"] == 30.0
    assert f["amount_ratio_customer_median"] == pytest.approx(100.0)
    assert f["amount_zscore_customer"] == 100.0  # capped (std floored)
    assert f["secs_since_last_txn"] == 1800
    dist = haversine_km(40.7128, -74.006, 51.5074, -0.1278)
    assert f["geo_distance_km_from_last"] == pytest.approx(dist)
    assert f["geo_speed_kmh"] == pytest.approx(dist / 0.5)
    assert f["distance_from_home_km"] == pytest.approx(dist)
    assert f["is_foreign_country"] == 1 and f["is_new_device"] == 1 and f["is_new_merchant"] == 1
    assert f["merchant_category_risk"] == 0.8
    assert f["channel_transfer"] == 1


def test_no_look_ahead(make_transaction: Callable[..., Transaction]) -> None:
    past = [make_transaction() for _ in range(3)]
    t = make_transaction()
    future = [make_transaction(amount=Decimal("9999.00")) for _ in range(3)]
    same_ts = make_transaction(timestamp=t.timestamp)
    assert build_features(t, past + future + [same_ts, t]) == build_features(t, past)


def test_other_customers_ignored(make_transaction: Callable[..., Transaction]) -> None:
    mine = [make_transaction() for _ in range(2)]
    other = [make_transaction(customer_id="CUST-000002", amount=Decimal("5000.00"))]
    t = make_transaction()
    assert build_features(t, mine + other) == build_features(t, mine)


def test_frame_matches_online_features(dataset_txns: list[Transaction]) -> None:
    frame = build_feature_frame(dataset_txns)
    assert list(frame.columns) == FEATURE_COLUMNS
    assert list(frame.index) == [t.transaction_id for t in dataset_txns]
    rng = np.random.default_rng(0)
    for i in rng.choice(len(dataset_txns), size=150, replace=False):
        t = dataset_txns[int(i)]
        history = [h for h in dataset_txns if h.customer_id == t.customer_id and h.timestamp < t.timestamp]
        online = build_features(t, history)
        assert frame.loc[t.transaction_id].to_dict() == pytest.approx(online, rel=1e-12, abs=1e-12)


def test_frame_matches_repo_history(txn_repo: TransactionsRepo, dataset_txns: list[Transaction]) -> None:
    subset = dataset_txns[:800]
    txn_repo.upsert_many(subset)
    frame = build_feature_frame(subset)
    for t in subset[::37]:
        online = build_features(t, txn_repo.history(t.customer_id, t.timestamp))
        assert frame.loc[t.transaction_id].to_dict() == pytest.approx(online, rel=1e-12, abs=1e-12)


def test_frame_is_finite(dataset_txns: list[Transaction]) -> None:
    frame = build_feature_frame(dataset_txns)
    assert np.isfinite(frame.to_numpy()).all()
    assert frame.dtypes.eq("float64").all()


def test_fraud_rows_look_different(dataset_txns: list[Transaction]) -> None:
    frame = build_feature_frame(dataset_txns)
    y = np.array([bool(t.is_fraud) for t in dataset_txns])
    seasoned = (frame["n_prior_txns"] >= 3).to_numpy()  # customers with some history
    fraud, legit = frame.loc[y & seasoned], frame.loc[~y & seasoned]
    assert fraud["is_new_device"].mean() > legit["is_new_device"].mean() + 0.2
    assert fraud["amount_ratio_customer_median"].median() > legit["amount_ratio_customer_median"].median()


def test_empty_frame() -> None:
    frame = build_feature_frame([])
    assert list(frame.columns) == FEATURE_COLUMNS and len(frame) == 0


@pytest.mark.parametrize("name", FEATURE_COLUMNS)
def test_describe_every_feature(name: str) -> None:
    for value in (0.0, 1.0, 7.5):
        text = describe_feature(name, value)
        assert isinstance(text, str) and text
