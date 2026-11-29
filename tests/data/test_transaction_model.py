from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from fraudintel.domain.transaction import FraudPattern, Transaction, format_timestamp


def _raw(**overrides):
    data = {
        "transaction_id": "TXN-00000001",
        "customer_id": "CUST-000001",
        "merchant_id": "MER-00001",
        "merchant_category": "grocery",
        "amount": "12.5",
        "currency": "USD",
        "timestamp": "2026-01-01T10:00:00+02:00",
        "channel": "ecommerce",
        "device_id": "DEV-0a1b2c3d",
        "country": "DE",
        "latitude": "52.52",
        "longitude": "13.405",
        "is_fraud": "1",
        "fraud_pattern": "card_testing",
    }
    data.update(overrides)
    return data


def test_valid_csv_like_record_is_normalised() -> None:
    txn = Transaction.model_validate(_raw())
    assert txn.amount == Decimal("12.50") and str(txn.amount) == "12.50"
    assert txn.timestamp == datetime(2026, 1, 1, 8, 0, tzinfo=UTC)
    assert txn.timestamp.utcoffset() == timedelta(0)
    assert txn.is_fraud is True and txn.fraud_pattern is FraudPattern.CARD_TESTING


def test_blank_labels_become_none() -> None:
    txn = Transaction.model_validate(_raw(is_fraud="", fraud_pattern=""))
    assert txn.is_fraud is None and txn.fraud_pattern is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("transaction_id", ""),
        ("transaction_id", "TXN-1"),
        ("customer_id", "CUST-1"),
        ("merchant_id", "MER-1"),
        ("device_id", "DEV-XYZ12345"),
        ("amount", "-5"),
        ("amount", "0"),
        ("amount", "1000000.01"),
        ("amount", "1.234"),
        ("amount", "abc"),
        ("amount", "NaN"),
        ("currency", "XXX"),
        ("currency", "usd"),
        ("country", "USA"),
        ("country", "us"),
        ("timestamp", "2026-01-01T10:00:00"),  # naive
        ("latitude", 91),
        ("longitude", -181),
        ("merchant_category", "casino"),
        ("channel", "fax"),
        ("fraud_pattern", "unknown"),
    ],
)
def test_invalid_values_rejected(field: str, value) -> None:
    with pytest.raises(ValidationError):
        Transaction.model_validate(_raw(**{field: value}))


def test_future_timestamp_rejected_but_small_skew_allowed() -> None:
    soon = datetime.now(UTC) + timedelta(minutes=2)
    Transaction.model_validate(_raw(timestamp=soon))
    with pytest.raises(ValidationError):
        Transaction.model_validate(_raw(timestamp=datetime.now(UTC) + timedelta(hours=1)))


def test_extra_fields_forbidden() -> None:
    with pytest.raises(ValidationError):
        Transaction.model_validate(_raw(note="x"))


def test_without_labels_and_format_timestamp() -> None:
    txn = Transaction.model_validate(_raw())
    public = txn.without_labels()
    assert "is_fraud" not in public and "fraud_pattern" not in public
    assert public["amount"] == "12.50"
    ts = datetime(2026, 1, 1, 12, 0, tzinfo=timezone(timedelta(hours=5)))
    assert format_timestamp(ts) == "2026-01-01T07:00:00.000000+00:00"
    assert format_timestamp(datetime(2026, 1, 1)) == "2026-01-01T00:00:00.000000+00:00"
