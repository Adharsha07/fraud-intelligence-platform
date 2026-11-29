"""Model registry: versioning, promotion, immutability, safe loading."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from fraudintel.domain.scoring import ModelMetrics
from fraudintel.errors import ConflictError, ModelNotTrainedError, NotFoundError, ValidationError
from fraudintel.ml.backends import SklearnBackend
from fraudintel.ml.registry import ModelRegistry

COLS = ["a", "b"]


@pytest.fixture(scope="module")
def tiny_backend() -> SklearnBackend:
    rng = np.random.default_rng(0)
    X = pd.DataFrame(rng.normal(size=(100, 2)), columns=COLS)
    b = SklearnBackend(seed=0, n_estimators=5)
    b.fit(X, (X["a"] > 0).astype(int).to_numpy(), None)
    return b


def _metrics(version: str, pr_auc: float = 0.9) -> ModelMetrics:
    return ModelMetrics(
        model_version=version,
        backend="sklearn",
        trained_at=datetime(2026, 3, 1, tzinfo=UTC),
        n_train=80,
        n_test=20,
        fraud_rate_train=0.5,
        fraud_rate_test=0.5,
        roc_auc=0.95,
        pr_auc=pr_auc,
        threshold=0.5,
        precision=0.9,
        recall=0.9,
        f1=0.9,
        confusion_matrix=[[9, 1], [1, 9]],
        feature_importance={"a": 1.0, "b": 0.0},
        data_seed=1,
    )


def test_empty_registry(tmp_path: Path) -> None:
    reg = ModelRegistry(tmp_path / "models")
    assert reg.current_version() is None
    assert reg.next_version() == "v1"
    assert reg.list_versions() == []
    with pytest.raises(ModelNotTrainedError):
        reg.load()


def test_save_promote_load(tmp_path: Path, tiny_backend: SklearnBackend) -> None:
    reg = ModelRegistry(tmp_path)
    path = reg.save("v1", tiny_backend, _metrics("v1"), COLS)
    assert {p.name for p in path.iterdir()} == {"model.joblib", "metrics.json", "features.json"}
    assert reg.current_version() is None  # save does not promote
    reg.promote("v1")
    assert reg.current_version() == "v1"
    backend, metrics = reg.load()
    assert metrics.model_version == "v1"
    assert reg.feature_columns("v1") == COLS
    X = pd.DataFrame([[0.5, 0.1]], columns=COLS)
    assert np.allclose(backend.predict_proba(X), tiny_backend.predict_proba(X))
    data = json.loads((tmp_path / "registry.json").read_text())
    assert data == {"current": "v1", "versions": ["v1"]}


def test_versions_are_immutable_and_kept(tmp_path: Path, tiny_backend: SklearnBackend) -> None:
    reg = ModelRegistry(tmp_path)
    reg.save("v1", tiny_backend, _metrics("v1", 0.8), COLS)
    reg.promote("v1")
    assert reg.next_version() == "v2"
    reg.save("v2", tiny_backend, _metrics("v2", 0.9), COLS)
    with pytest.raises(ConflictError):
        reg.save("v2", tiny_backend, _metrics("v2"), COLS)
    reg.promote("v2")
    assert [m.model_version for m in reg.list_versions()] == ["v1", "v2"]
    assert reg.load("v1")[1].pr_auc == 0.8
    assert reg.next_version() == "v3"


def test_next_version_counts_orphan_dirs(tmp_path: Path) -> None:
    (tmp_path / "v7").mkdir()
    assert ModelRegistry(tmp_path).next_version() == "v8"


def test_invalid_versions_rejected(tmp_path: Path, tiny_backend: SklearnBackend) -> None:
    reg = ModelRegistry(tmp_path)
    for bad in ("../x", "v0", "1", "v1/../../etc", ""):
        with pytest.raises(ValidationError):
            reg.load(bad)
    with pytest.raises(ValidationError):
        reg.save("v1", tiny_backend, _metrics("v2"), COLS)  # mismatched metrics version
    with pytest.raises(NotFoundError):
        reg.promote("v5")
    with pytest.raises(NotFoundError):
        reg.load("v5")
    with pytest.raises(NotFoundError):
        reg.get_metrics("v5")


# ----------------------------------------------------------------------------- fix cycle 1 (B3, B15)


def test_corrupt_features_json_is_storage_error(tmp_path: Path, tiny_backend: SklearnBackend) -> None:
    from fraudintel.errors import StorageError

    reg = ModelRegistry(tmp_path)
    reg.save("v1", tiny_backend, _metrics("v1"), COLS)
    reg.promote("v1")
    feats = tmp_path / "v1" / "features.json"
    for bad in ("{not json", json.dumps({"backend": "sklearn"}), json.dumps([1, 2])):
        feats.write_text(bad)
        with pytest.raises(StorageError):
            reg.feature_columns("v1")
        with pytest.raises(StorageError):
            reg.load("v1")


_HOLD_LOCK = """
import sys, time
from fraudintel.ml.registry import ModelRegistry
with ModelRegistry(sys.argv[1]).lock():
    print("locked", flush=True)
    time.sleep(float(sys.argv[2]))
"""


def test_lock_is_held_across_processes(tmp_path: Path) -> None:
    import fcntl
    import subprocess
    import sys
    import time

    proc = subprocess.Popen(
        [sys.executable, "-c", _HOLD_LOCK, str(tmp_path), "1.5"], stdout=subprocess.PIPE, text=True
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "locked"
        with open(tmp_path / ".lock", "a+b") as fh, pytest.raises(BlockingIOError):
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        started = time.monotonic()
        with ModelRegistry(tmp_path).lock():  # blocks until the other process releases it
            waited = time.monotonic() - started
        assert waited > 0.3
    finally:
        proc.wait(timeout=30)


_SAVE_ONE = """
import sys
from datetime import UTC, datetime
import numpy as np, pandas as pd
from fraudintel.domain.scoring import ModelMetrics
from fraudintel.ml.backends import SklearnBackend
from fraudintel.ml.registry import ModelRegistry
X = pd.DataFrame(np.random.default_rng(0).normal(size=(50, 2)), columns=["a", "b"])
b = SklearnBackend(seed=0, n_estimators=3)
b.fit(X, (X["a"] > 0).astype(int).to_numpy(), None)
reg = ModelRegistry(sys.argv[1])
for _ in range(3):
    with reg.lock():
        v = reg.next_version()
        m = ModelMetrics(model_version=v, backend="sklearn", trained_at=datetime.now(UTC), n_train=1, n_test=1,
            fraud_rate_train=0.5, fraud_rate_test=0.5, roc_auc=0.5, pr_auc=0.5, threshold=0.5, precision=0.5,
            recall=0.5, f1=0.5, confusion_matrix=[[1, 0], [0, 1]], feature_importance={"a": 1.0, "b": 0.0})
        reg.save(v, b, m, ["a", "b"])
        reg.promote(v)
"""


def test_concurrent_processes_allocate_distinct_versions(tmp_path: Path) -> None:
    import subprocess
    import sys

    procs = [subprocess.Popen([sys.executable, "-c", _SAVE_ONE, str(tmp_path)]) for _ in range(3)]
    assert [p.wait(timeout=120) for p in procs] == [0, 0, 0]
    reg = ModelRegistry(tmp_path)
    assert reg.versions() == [f"v{i}" for i in range(1, 10)]
    assert reg.current_version() in reg.versions()


def test_lock_is_reentrant(tmp_path: Path) -> None:
    reg = ModelRegistry(tmp_path)
    with reg.lock(), reg.lock():
        assert reg.next_version() == "v1"
