"""Synthetic generator (AC1): exact row count, fraud rate within +-2 pp, byte-identical per seed."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pandas as pd
import pytest

from fraudintel.data.generator import CSV_COLUMNS, INVALID_KINDS, GeneratorConfig, generate, write_csv
from fraudintel.data.ingest import validate_records
from fraudintel.domain.transaction import FraudPattern
from fraudintel.errors import ValidationError


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize(("n", "rate"), [(1000, 0.03), (2500, 0.05), (1200, 0.10), (500, 0.0)])
def test_row_count_and_fraud_rate(n: int, rate: float) -> None:
    df = generate(GeneratorConfig(n_transactions=n, fraud_rate=rate, seed=3))
    assert len(df) == n
    observed = df["is_fraud"].astype(int).mean()
    assert abs(observed - rate) <= 0.02
    assert int(df["is_fraud"].astype(int).sum()) == round(rate * n)


def test_columns_sorted_and_unique_ids(small_dataset: pd.DataFrame) -> None:
    df = small_dataset
    assert list(df.columns) == list(CSV_COLUMNS)
    assert df["transaction_id"].is_unique
    ts = pd.to_datetime(df["timestamp"], utc=True)
    assert ts.is_monotonic_increasing
    assert df["transaction_id"].tolist() == sorted(df["transaction_id"])


def test_all_generated_rows_are_valid(small_dataset: pd.DataFrame) -> None:
    valid, rejected = validate_records(small_dataset.to_dict("records"))
    assert rejected == []
    assert len(valid) == len(small_dataset)


def test_every_fraud_pattern_present(small_dataset: pd.DataFrame) -> None:
    patterns = set(small_dataset.loc[small_dataset["is_fraud"].astype(int) == 1, "fraud_pattern"])
    assert patterns == {p.value for p in FraudPattern}
    legit_patterns = set(small_dataset.loc[small_dataset["is_fraud"].astype(int) == 0, "fraud_pattern"])
    assert legit_patterns == {""}


def test_same_seed_byte_identical_csv(tmp_path: Path) -> None:
    cfg = GeneratorConfig(n_transactions=1500, seed=11)
    a = write_csv(generate(cfg), tmp_path / "a.csv")
    b = write_csv(generate(cfg), tmp_path / "sub" / "b.csv")
    assert _sha(a) == _sha(b)


def test_different_seed_differs(tmp_path: Path) -> None:
    a = write_csv(generate(GeneratorConfig(n_transactions=800, seed=1)), tmp_path / "a.csv")
    b = write_csv(generate(GeneratorConfig(n_transactions=800, seed=2)), tmp_path / "b.csv")
    assert _sha(a) != _sha(b)


def test_amount_and_coordinate_rounding(small_dataset: pd.DataFrame) -> None:
    assert small_dataset["amount"].str.fullmatch(r"\d+\.\d{2}").all()
    for col in ("latitude", "longitude"):
        assert (small_dataset[col].round(4) == small_dataset[col]).all()


def test_invalid_rows_appended_and_rejected() -> None:
    cfg = GeneratorConfig(n_transactions=500, seed=5, invalid_rate=0.02)
    df = generate(cfg)
    assert len(df) == 500 + cfg.n_invalid == 510
    valid, rejected = validate_records(df.to_dict("records"))
    assert len(valid) == 500
    assert len(rejected) == 10
    assert {r.row_index for r in rejected} == set(range(500, 510))
    assert len(INVALID_KINDS) == 5


@pytest.mark.parametrize(
    "kwargs",
    [
        {"n_transactions": 0},
        {"fraud_rate": 0.6},
        {"fraud_rate": -0.1},
        {"days": 0},
        {"invalid_rate": 2.0},
        {"subtle_fraud_rate": 1.5},
        {"label_noise_rate": -0.1},
        {"label_noise_rate": 0.9},
    ],
)
def test_config_validation(kwargs: dict) -> None:
    with pytest.raises(ValidationError):
        GeneratorConfig(**kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"subtle_fraud_rate": 0.0, "label_noise_rate": 0.0, "hard_legit_rate": 0.0},
        {"subtle_fraud_rate": 1.0, "label_noise_rate": 0.0},
        {"label_noise_rate": 0.5},
    ],
)
def test_realism_knobs_keep_counts_and_patterns(kwargs: dict) -> None:
    """AC1 holds and every pattern label is still produced at the extremes of the realism knobs."""
    cfg = GeneratorConfig(n_transactions=3000, seed=13, **kwargs)
    df = generate(cfg)
    assert len(df) == 3000
    assert int(df["is_fraud"].astype(int).sum()) == cfg.n_fraud
    patterns = set(df.loc[df["is_fraud"].astype(int) == 1, "fraud_pattern"])
    assert patterns == {p.value for p in FraudPattern}
    valid, rejected = validate_records(df.to_dict("records"))
    assert rejected == [] and len(valid) == 3000


def test_fraud_is_not_trivially_separable(small_dataset: pd.DataFrame) -> None:
    """T13: a share of fraud looks normal (small, home-country, known device) and some legit rows
    look suspicious (foreign, small-ticket bursts, high-risk categories)."""
    df = small_dataset.assign(
        amount=small_dataset["amount"].astype(float), is_fraud=small_dataset["is_fraud"].astype(int)
    )
    fraud, legit = df[df["is_fraud"] == 1], df[df["is_fraud"] == 0]
    home = df.groupby("customer_id")["country"].agg(lambda s: s.mode().iloc[0])
    fraud_at_home = (fraud["country"] == fraud["customer_id"].map(home)).mean()
    legit_abroad = (legit["country"] != legit["customer_id"].map(home)).sum()
    assert fraud_at_home > 0.5
    assert legit_abroad > 0
    assert (legit["amount"] < 5).sum() > 0
    assert legit["merchant_category"].isin(["crypto", "gambling", "money_transfer", "gift_cards"]).sum() > 0


_HASHSEED_SCRIPT = """
import hashlib, sys
from fraudintel.data.generator import GeneratorConfig, generate, write_csv
path = sys.argv[1]
write_csv(generate(GeneratorConfig(n_transactions=1500, seed=7, invalid_rate=0.01)), path)
print(hashlib.sha256(open(path, "rb").read()).hexdigest())
"""


def test_same_seed_identical_across_processes_with_different_hash_seeds(tmp_path: Path) -> None:
    """DEF-01: output must not depend on PYTHONHASHSEED (set/frozenset iteration order)."""
    import os
    import subprocess
    import sys

    digests = []
    for hash_seed in ("0", "1", "12345"):
        env = {**os.environ, "PYTHONHASHSEED": hash_seed}
        out = subprocess.run(
            [sys.executable, "-c", _HASHSEED_SCRIPT, str(tmp_path / f"t{hash_seed}.csv")],
            env=env,
            capture_output=True,
            text=True,
            check=True,
            timeout=120,
        )
        digests.append(out.stdout.strip())
    assert len(set(digests)) == 1, digests
