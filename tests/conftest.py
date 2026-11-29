"""Shared pytest fixtures (ARCHITECTURE.md section 8). Owned by eng-a.

Isolation guarantees (autouse, every test):

* every ``FRAUDINTEL_*`` variable from the outer shell is removed, dotenv loading is disabled
  (``FRAUDINTEL_ENV_FILE=""``) and all paths point under the test's ``tmp_path``
  -> tests never read ``.env`` or touch the real ``data/``, ``artifacts/`` or ``reports/``;
* ``FRAUDINTEL_ENV=test``, ``MODEL_BACKEND=sklearn``, ``LLM_PROVIDER=template``,
  ``EMBEDDING_PROVIDER=hashing``, ``API_KEY=test-key``;
* the real policy docs are copied into the tmp ``policies_dir`` (read-only source untouched);
* the ``get_settings()`` cache is cleared before and after each test;
* outbound network is blocked: any socket connect to a non-loopback address, or to the Ollama
  port 11434 on loopback, raises ``BlockedNetworkError`` (an ``OSError`` -> httpx raises
  ``httpx.ConnectError`` -> provider fallbacks kick in). Tests marked ``@pytest.mark.ollama`` are exempt.
* LangSmith / LangChain tracing env vars are removed.
"""

from __future__ import annotations

import itertools
import os
import shutil
import socket
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from fraudintel.config import PROJECT_ROOT, Settings, get_settings, reset_settings
from fraudintel.domain.scoring import RiskBand, ScoreResult, ShapContribution, risk_band_for
from fraudintel.domain.transaction import Channel, MerchantCategory, Transaction
from fraudintel.storage.db import Database, connect, init_db
from fraudintel.storage.investigations_repo import InvestigationsRepo
from fraudintel.storage.policy_chunks_repo import PolicyChunksRepo
from fraudintel.storage.scores_repo import ScoresRepo
from fraudintel.storage.transactions_repo import TransactionsRepo

TEST_API_KEY = "test-key"
OLLAMA_PORT = 11434
REAL_POLICIES_DIR = PROJECT_ROOT / "data" / "policies"
_TRACING_VARS = (
    "LANGSMITH_TRACING",
    "LANGSMITH_API_KEY",
    "LANGCHAIN_TRACING_V2",
    "LANGCHAIN_API_KEY",
    "LANGCHAIN_ENDPOINT",
    "LANGSMITH_ENDPOINT",
)


# ----------------------------------------------------------------------------- env / settings


def _test_env(root: Path) -> dict[str, str]:
    return {
        "FRAUDINTEL_ENV_FILE": "",
        "FRAUDINTEL_ENV": "test",
        "FRAUDINTEL_PROJECT_ROOT": str(root),
        "FRAUDINTEL_API_KEY": TEST_API_KEY,
        "FRAUDINTEL_DATA_DIR": str(root / "data"),
        "FRAUDINTEL_DB_PATH": str(root / "data" / "app.db"),
        "FRAUDINTEL_CHECKPOINT_DB_PATH": str(root / "data" / "checkpoints.db"),
        "FRAUDINTEL_MODELS_DIR": str(root / "artifacts" / "models"),
        "FRAUDINTEL_REPORTS_DIR": str(root / "reports" / "generated"),
        "FRAUDINTEL_POLICIES_DIR": str(root / "data" / "policies"),
        "FRAUDINTEL_RAW_DATA_PATH": str(root / "data" / "raw" / "transactions.csv"),
        "FRAUDINTEL_MODEL_BACKEND": "sklearn",
        "FRAUDINTEL_LLM_PROVIDER": "template",
        "FRAUDINTEL_EMBEDDING_PROVIDER": "hashing",
        "FRAUDINTEL_LOG_LEVEL": "WARNING",
        "FRAUDINTEL_LOG_FORMAT": "text",
    }


@pytest.fixture
def tmp_data_dir(tmp_path: Path) -> Path:
    """Root of this test's isolated project tree (``<tmp>/fi``) - all settings paths live under it."""
    root = tmp_path / "fi"
    root.mkdir(exist_ok=True)
    return root


@pytest.fixture(autouse=True)
def _isolated_settings(tmp_data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for key in list(os.environ):
        if key.upper().startswith("FRAUDINTEL_"):
            monkeypatch.delenv(key, raising=False)
    for key in _TRACING_VARS:
        monkeypatch.delenv(key, raising=False)
    for key, value in _test_env(tmp_data_dir).items():
        monkeypatch.setenv(key, value)
    policies = tmp_data_dir / "data" / "policies"
    if REAL_POLICIES_DIR.is_dir() and not policies.exists():
        shutil.copytree(REAL_POLICIES_DIR, policies)
    else:
        policies.mkdir(parents=True, exist_ok=True)
    reset_settings()
    yield
    reset_settings()


@pytest.fixture
def reset_settings_cache() -> Iterator[Callable[[], None]]:
    """Returns ``reset_settings``; also clears the cache on teardown."""
    reset_settings()
    yield reset_settings
    reset_settings()


@pytest.fixture
def tmp_settings() -> Settings:
    """The isolated test ``Settings`` (what ``get_settings()`` returns in this test)."""
    settings = get_settings()
    settings.ensure_dirs()
    return settings


@pytest.fixture
def override_settings(monkeypatch: pytest.MonkeyPatch) -> Callable[..., Settings]:
    """``override_settings(rag_top_k=2, llm_provider="ollama")`` -> sets the env vars, clears the
    cache and returns the new ``get_settings()``. Values are stringified (bools -> true/false)."""

    def _override(**overrides: Any) -> Settings:
        for key, value in overrides.items():
            if isinstance(value, bool):
                text = "true" if value else "false"
            elif value is None:
                text = ""
            else:
                text = str(value)
            monkeypatch.setenv(f"FRAUDINTEL_{key.upper()}", text)
        reset_settings()
        return get_settings()

    return _override


# ----------------------------------------------------------------------------- network guard


class BlockedNetworkError(ConnectionRefusedError):
    """Raised by the test network guard."""


def _is_allowed(address: Any) -> bool:
    if isinstance(address, (str, bytes)):  # AF_UNIX
        return True
    if not isinstance(address, tuple) or len(address) < 2:
        return True
    host, port = str(address[0]), address[1]
    loopback = host in {"127.0.0.1", "::1", "localhost"} or host.startswith("127.")
    return loopback and port != OLLAMA_PORT


@pytest.fixture(autouse=True)
def _block_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.node.get_closest_marker("ollama"):
        return
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def guarded_connect(self: socket.socket, address: Any) -> Any:
        if not _is_allowed(address):
            raise BlockedNetworkError(f"network access blocked in tests: {address!r}")
        return real_connect(self, address)

    def guarded_connect_ex(self: socket.socket, address: Any) -> Any:
        if not _is_allowed(address):
            raise BlockedNetworkError(f"network access blocked in tests: {address!r}")
        return real_connect_ex(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)


# ----------------------------------------------------------------------------- database / repos


@pytest.fixture
def db(tmp_settings: Settings) -> Database:
    """Initialised ``Database`` at ``tmp_settings.db_path``."""
    return init_db(tmp_settings)


@pytest.fixture
def db_conn(db: Database) -> Iterator[Any]:
    """A single open connection to the initialised tmp DB (closed on teardown)."""
    conn = connect(db.path)
    try:
        yield conn
    finally:
        conn.close()


@pytest.fixture
def txn_repo(db: Database) -> TransactionsRepo:
    return TransactionsRepo(db)


@pytest.fixture
def scores_repo(db: Database) -> ScoresRepo:
    return ScoresRepo(db)


@pytest.fixture
def inv_repo(db: Database) -> InvestigationsRepo:
    return InvestigationsRepo(db)


@pytest.fixture
def chunks_repo(db: Database) -> PolicyChunksRepo:
    return PolicyChunksRepo(db)


# ----------------------------------------------------------------------------- object factories

BASE_TS = datetime(2026, 1, 1, 8, 0, tzinfo=UTC)


@pytest.fixture
def make_transaction() -> Callable[..., Transaction]:
    """Factory for valid ``Transaction`` objects. Sequential ids ``TXN-00000001``...; the i-th
    transaction is at ``BASE_TS + i minutes``. Any field can be overridden by keyword."""
    counter = itertools.count(1)

    def _make(**overrides: Any) -> Transaction:
        n = next(counter)
        data: dict[str, Any] = {
            "transaction_id": f"TXN-{n:08d}",
            "customer_id": "CUST-000001",
            "merchant_id": "MER-00001",
            "merchant_category": MerchantCategory.GROCERY,
            "amount": Decimal("42.50"),
            "currency": "USD",
            "timestamp": BASE_TS + timedelta(minutes=n),
            "channel": Channel.CARD_PRESENT,
            "device_id": "DEV-0000abcd",
            "country": "US",
            "latitude": 40.7128,
            "longitude": -74.006,
            "is_fraud": False,
            "fraud_pattern": None,
        }
        data.update(overrides)
        return Transaction(**data)

    return _make


@pytest.fixture
def make_score_result() -> Callable[..., ScoreResult]:
    """Factory: ``make_score_result("TXN-00000001", probability=0.9)`` -> a consistent ScoreResult
    (risk band / flagged from the default 0.30 / 0.70 thresholds, 5 SHAP contributions)."""

    def _make(
        transaction_id: str = "TXN-00000001", probability: float = 0.85, **overrides: Any
    ) -> ScoreResult:
        band = risk_band_for(probability, 0.30, 0.70)
        contributions = [
            ShapContribution(
                feature=f"feature_{i}",
                value=float(i),
                contribution=round(1.0 / (i + 1), 4),
                description=f"Feature {i} raised risk",
            )
            for i in range(5)
        ]
        data: dict[str, Any] = {
            "transaction_id": transaction_id,
            "probability": probability,
            "risk_band": band,
            "flagged": band is not RiskBand.LOW,
            "model_version": "v1",
            "base_value": -3.2,
            "top_contributions": contributions,
            "features": {f"feature_{i}": float(i) for i in range(5)},
            "scored_at": datetime(2026, 3, 1, tzinfo=UTC),
        }
        data.update(overrides)
        return ScoreResult(**data)

    return _make


@pytest.fixture
def ingested_transactions(
    txn_repo: TransactionsRepo, make_transaction: Callable[..., Transaction]
) -> list[Transaction]:
    """Five transactions of CUST-000001 already stored in the tmp DB."""
    txns = [make_transaction() for _ in range(5)]
    txn_repo.upsert_many(txns)
    return txns


# ----------------------------------------------------------------------------- data / ML (T12)


@pytest.fixture(scope="session")
def small_dataset() -> Any:
    """Synthetic DataFrame (n=3000, seed=7). Skips until ``fraudintel.data.generator`` exists."""
    gen = pytest.importorskip("fraudintel.data.generator")
    return gen.generate(gen.GeneratorConfig(n_transactions=3000, seed=7))


@pytest.fixture(scope="session")
def trained_env(tmp_path_factory: pytest.TempPathFactory, small_dataset: Any) -> SimpleNamespace:
    """Session-scoped: ingest ``small_dataset`` into its own tmp DB and train once (sklearn).

    Returns ``SimpleNamespace(settings, db, registry, metrics)``. Note: its ``settings`` differ from
    the per-test ``tmp_settings`` (separate tmp tree) - use ``trained_env.settings`` with it.
    Skips until the data/ML modules exist.
    """
    gen = pytest.importorskip("fraudintel.data.generator")
    ingest = pytest.importorskip("fraudintel.data.ingest")
    train_mod = pytest.importorskip("fraudintel.ml.train")
    registry_mod = pytest.importorskip("fraudintel.ml.registry")

    root = tmp_path_factory.mktemp("trained")
    env = _test_env(root)
    kwargs = {k.removeprefix("FRAUDINTEL_").lower(): v for k, v in env.items() if k != "FRAUDINTEL_ENV_FILE"}
    settings = Settings(_env_file=None, **kwargs)  # type: ignore[call-arg]
    database = init_db(settings)
    csv_path = gen.write_csv(small_dataset, settings.raw_data_path)
    ingest.ingest_csv(csv_path, TransactionsRepo(database))
    metrics = train_mod.train(settings, promote_policy="always")
    registry = registry_mod.ModelRegistry(settings.models_dir)
    return SimpleNamespace(settings=settings, db=database, registry=registry, metrics=metrics)


@pytest.fixture(scope="session")
def trained_registry(trained_env: SimpleNamespace) -> Any:
    """``ModelRegistry`` with one promoted version trained on ``small_dataset`` (see ``trained_env``)."""
    return trained_env.registry
