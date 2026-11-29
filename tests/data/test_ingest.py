"""Ingestion (AC2): malformed records rejected with reasons and counted; valid records queryable."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from fraudintel.data.generator import GeneratorConfig, generate, write_csv
from fraudintel.data.ingest import MAX_REPORTED_ERRORS, ingest_csv, ingest_records, validate_records
from fraudintel.errors import ValidationError
from fraudintel.storage.transactions_repo import TransactionsRepo


def _good(i: int = 1, **overrides: Any) -> dict[str, Any]:
    rec = {
        "transaction_id": f"TXN-{i:08d}",
        "customer_id": "CUST-000001",
        "merchant_id": "MER-00001",
        "merchant_category": "grocery",
        "amount": "25.40",
        "currency": "USD",
        "timestamp": f"2026-01-01T10:{i % 60:02d}:00+00:00",
        "channel": "card_present",
        "device_id": "DEV-0000abcd",
        "country": "US",
        "latitude": "40.7128",
        "longitude": "-74.0060",
        "is_fraud": "0",
        "fraud_pattern": "",
    }
    rec.update(overrides)
    return rec


def test_rejects_malformed_and_counts(txn_repo: TransactionsRepo) -> None:
    records = [
        _good(1),
        _good(2, amount="-5.00"),
        _good(3, currency="XXX"),
        _good(4, transaction_id=""),
        _good(5, timestamp="2026-01-01T10:00:00"),  # naive
        _good(6),
    ]
    report = ingest_records(records, txn_repo)
    assert (report.received, report.accepted, report.rejected, report.duplicates) == (6, 2, 4, 0)
    by_row = {e.row_index: e for e in report.errors}
    assert set(by_row) == {1, 2, 3, 4}
    assert any(m.startswith("amount") for m in by_row[1].errors)
    assert any(m.startswith("currency") for m in by_row[2].errors)
    assert by_row[3].transaction_id is None and any(m.startswith("transaction_id") for m in by_row[3].errors)
    assert any(m.startswith("timestamp") for m in by_row[4].errors)
    assert report.rejection_reasons == {"amount": 1, "currency": 1, "timestamp": 1, "transaction_id": 1}
    # valid records are queryable
    assert txn_repo.count() == 2
    stored = txn_repo.get("TXN-00000001")
    assert stored is not None and str(stored.amount) == "25.40"
    assert txn_repo.get("TXN-00000002") is None


def test_missing_required_field_rejected(txn_repo: TransactionsRepo) -> None:
    rec = _good(1)
    del rec["transaction_id"]
    report = ingest_records([rec], txn_repo)
    assert report.rejected == 1 and report.accepted == 0
    assert report.errors[0].errors[0].startswith("transaction_id")


def test_non_mapping_record_rejected(txn_repo: TransactionsRepo) -> None:
    report = ingest_records(["not a dict", _good(1)], txn_repo)  # type: ignore[list-item]
    assert (report.accepted, report.rejected) == (1, 1)


def test_reingestion_is_idempotent(txn_repo: TransactionsRepo) -> None:
    records = [_good(i) for i in range(1, 6)]
    first = ingest_records(records, txn_repo)
    second = ingest_records([*records, _good(1)], txn_repo)
    assert first.accepted == 5
    assert (second.accepted, second.duplicates, second.received) == (0, 6, 6)
    assert txn_repo.count() == 5


def test_errors_capped(txn_repo: TransactionsRepo) -> None:
    bad = [_good(i, currency="ZZZ") for i in range(1, MAX_REPORTED_ERRORS + 21)]
    report = ingest_records(bad, txn_repo)
    assert report.rejected == MAX_REPORTED_ERRORS + 20
    assert len(report.errors) == MAX_REPORTED_ERRORS


def test_validate_records_returns_all() -> None:
    valid, rejected = validate_records([_good(1), _good(2, latitude="123")])
    assert len(valid) == 1 and len(rejected) == 1
    assert rejected[0].transaction_id == "TXN-00000002"


def test_ingest_csv_round_trip(tmp_path: Path, txn_repo: TransactionsRepo) -> None:
    df = generate(GeneratorConfig(n_transactions=400, seed=9, invalid_rate=0.025))
    path = write_csv(df, tmp_path / "t.csv")
    report = ingest_csv(path, txn_repo)
    assert (report.received, report.accepted, report.rejected) == (410, 400, 10)
    assert txn_repo.count() == 400
    first = df.iloc[0]
    stored = txn_repo.get(first["transaction_id"])
    assert stored is not None
    assert stored.is_fraud == bool(int(first["is_fraud"]))


def test_ingest_csv_missing_columns(tmp_path: Path, txn_repo: TransactionsRepo) -> None:
    path = tmp_path / "bad.csv"
    pd.DataFrame([{"transaction_id": "TXN-00000001", "amount": "1.00"}]).to_csv(path, index=False)
    with pytest.raises(ValidationError, match="missing required columns"):
        ingest_csv(path, txn_repo)


def test_ingest_csv_extra_cells_rejected(tmp_path: Path, txn_repo: TransactionsRepo) -> None:
    good = _good(1)
    header = ",".join(good)
    row = ",".join(str(v) for v in good.values())
    path = tmp_path / "extra.csv"
    path.write_text(
        f"{header}\n{row}\n{row.replace('TXN-00000001', 'TXN-00000002')},surplus\n", encoding="utf-8"
    )
    report = ingest_csv(path, txn_repo)
    assert (report.accepted, report.rejected) == (1, 1)


def _csv_lines(n: int) -> tuple[str, list[str]]:
    header = ",".join(_good(1))
    rows = [",".join(str(v) for v in _good(i).values()) for i in range(1, n + 1)]
    return header, rows


def test_ingest_csv_invalid_utf8_mid_stream_is_validation_error(
    tmp_path: Path, txn_repo: TransactionsRepo
) -> None:
    # Enough rows that the bad byte lies well past the first read buffer (decode happens lazily).
    header, rows = _csv_lines(300)
    path = tmp_path / "bad_utf8.csv"
    path.write_bytes((header + "\n" + "\n".join(rows) + "\n").encode() + b"TXN-\xff\xfe,broken\n")
    with pytest.raises(ValidationError, match="not valid UTF-8") as info:
        ingest_csv(path, txn_repo)
    ctx = info.value.context
    assert ctx["reason"] == "not valid UTF-8"
    assert 0 < ctx["rows_read"] <= 300
    assert ctx["row_number"] == ctx["rows_read"] + 1


def test_ingest_csv_malformed_csv_mid_stream_is_validation_error(
    tmp_path: Path, txn_repo: TransactionsRepo
) -> None:
    import csv

    header, rows = _csv_lines(5)
    huge = "x" * (csv.field_size_limit() + 10)  # exceeds the csv module's field size limit -> csv.Error
    path = tmp_path / "bad.csv"
    path.write_text(header + "\n" + "\n".join(rows) + f"\nTXN-99999999,{huge}\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="malformed CSV at data row 6") as info:
        ingest_csv(path, txn_repo)
    assert info.value.context["rows_read"] == 5
    assert info.value.context["row_number"] == 6


def test_ingest_csv_invalid_utf8_in_header(tmp_path: Path, txn_repo: TransactionsRepo) -> None:
    path = tmp_path / "bad_header.csv"
    path.write_bytes(b"transaction_id,\xff\n")
    with pytest.raises(ValidationError, match="not valid UTF-8") as info:
        ingest_csv(path, txn_repo)
    assert info.value.context["rows_read"] == 0
