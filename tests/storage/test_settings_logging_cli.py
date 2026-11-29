"""Contract tests for config.py, errors.py, logging_setup.py and cli.py (eng-a core modules)."""

from __future__ import annotations

import io
import json
import logging
import re
import socket
from pathlib import Path

import pytest
from pydantic import ValidationError

from fraudintel import cli
from fraudintel.config import PROJECT_ROOT, Settings, get_settings
from fraudintel.errors import (
    ConflictError,
    FraudIntelError,
    IndexNotBuiltError,
    ModelNotTrainedError,
    NotFoundError,
    ProviderUnavailableError,
)
from fraudintel.errors import ValidationError as DomainValidationError
from fraudintel.logging_setup import REDACTED, configure_logging


# ----------------------------------------------------------------------------- settings
def test_every_env_example_key_is_declared() -> None:
    keys = re.findall(r"^\s*(FRAUDINTEL_[A-Z0-9_]+)\s*=", (PROJECT_ROOT / ".env.example").read_text(), re.M)
    assert keys, ".env.example should declare FRAUDINTEL_ keys"
    fields = {f"FRAUDINTEL_{name.upper()}" for name in Settings.model_fields}
    assert sorted(set(keys) - fields) == []


def test_defaults_without_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(Settings.model_fields):
        monkeypatch.delenv(f"FRAUDINTEL_{key.upper()}", raising=False)
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.ollama_chat_model == "llama3.2:3b"
    assert s.ollama_embed_model == "nomic-embed-text"
    assert s.model_backend == "auto" and s.llm_provider == "auto" and s.embedding_provider == "auto"
    assert s.api_key is None and s.api_key_value is None
    assert (s.risk_medium_threshold, s.risk_high_threshold, s.shap_top_k) == (0.30, 0.70, 5)
    assert s.db_path == PROJECT_ROOT / "data" / "app.db"
    assert s.db_path.is_absolute() and s.models_dir == PROJECT_ROOT / "artifacts" / "models"


def test_test_settings_are_isolated(tmp_settings: Settings, tmp_data_dir: Path) -> None:
    assert tmp_settings.env == "test"
    assert tmp_settings.model_backend == "sklearn"
    assert tmp_settings.llm_provider == "template" and tmp_settings.embedding_provider == "hashing"
    assert tmp_settings.api_key_value == "test-key"
    for path in (
        tmp_settings.db_path,
        tmp_settings.checkpoint_db_path,
        tmp_settings.models_dir,
        tmp_settings.reports_dir,
        tmp_settings.policies_dir,
        tmp_settings.raw_data_path,
    ):
        assert tmp_data_dir in path.parents
    assert any(tmp_settings.policies_dir.glob("*.md"))


def test_get_settings_is_cached_and_overridable(override_settings) -> None:
    assert get_settings() is get_settings()
    s = override_settings(rag_top_k=2, log_format="JSON")
    assert s.rag_top_k == 2 and s.log_format == "json"
    assert get_settings() is s


def test_secret_not_in_repr(tmp_settings: Settings) -> None:
    assert "test-key" not in repr(tmp_settings) and "test-key" not in str(tmp_settings.model_dump())


def test_relative_paths_resolve_against_project_root(tmp_path: Path) -> None:
    s = Settings(_env_file=None, project_root=tmp_path, db_path="x/app.db")  # type: ignore[call-arg]
    assert s.db_path == tmp_path.resolve() / "x" / "app.db"


def test_dotenv_unknown_keys_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FRAUDINTEL_RAG_TOP_K", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("FRAUDINTEL_RAG_TOP_K=7\nFRAUDINTEL_NOT_A_SETTING=1\nOTHER=2\n")
    s = Settings(_env_file=env_file)  # type: ignore[call-arg]
    assert s.rag_top_k == 7


@pytest.mark.parametrize(
    "overrides",
    [
        {"risk_medium_threshold": 0.8, "risk_high_threshold": 0.7},
        {"shap_top_k": 2},
        {"chunk_size": 200, "chunk_overlap": 200},
        {"ollama_base_url": "http://example.com:11434"},
        {"ollama_base_url": "ftp://localhost"},
        {"ollama_chat_model": "gpt-oss:120b-cloud"},
        {"model_backend": "lightgbm"},
        {"llm_provider": "openai"},
        {"embedding_provider": "openai"},
    ],
)
def test_invalid_settings_rejected(overrides: dict) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **overrides)  # type: ignore[call-arg]


def test_remote_ollama_requires_opt_in() -> None:
    s = Settings(_env_file=None, ollama_base_url="http://gpu-box:11434", allow_remote_ollama=True)  # type: ignore[call-arg]
    assert s.ollama_base_url == "http://gpu-box:11434"


def test_blank_api_key_is_none() -> None:
    assert Settings(_env_file=None, api_key="  ").api_key is None  # type: ignore[call-arg]


# ----------------------------------------------------------------------------- errors
def test_error_hierarchy_and_codes() -> None:
    for cls, status in (
        (NotFoundError, 404),
        (ConflictError, 409),
        (DomainValidationError, 422),
        (ModelNotTrainedError, 503),
        (IndexNotBuiltError, 503),
        (ProviderUnavailableError, 503),
    ):
        err = cls("msg")
        assert isinstance(err, FraudIntelError) and cls.http_status == status
        assert str(err) == "msg" and err.code
    err = ConflictError("active", context={"investigation_id": "INV-0123456789ab"})
    assert err.code == "conflict" and err.context["investigation_id"] == "INV-0123456789ab"


# ----------------------------------------------------------------------------- logging
def _log_line(settings: Settings, fmt: str, *args, **extra) -> str:
    stream = io.StringIO()
    handler = configure_logging(settings, fmt=fmt, level="INFO", stream=stream)
    try:
        logging.getLogger("fraudintel.test").info(*args, extra=extra)
    finally:
        logging.getLogger().removeHandler(handler)
    return stream.getvalue().strip()


def test_text_logging_key_value_and_redaction(tmp_settings: Settings) -> None:
    line = _log_line(
        tmp_settings, "text", "key is %s", "test-key", txn_id="TXN-00000001", x_api_key="test-key"
    )
    assert "test-key" not in line
    assert REDACTED in line and "txn_id=TXN-00000001" in line and " INFO fraudintel.test " in line


def test_json_logging(tmp_settings: Settings) -> None:
    payload = json.loads(_log_line(tmp_settings, "json", "scored", latency_ms=3, password="hunter2"))
    assert payload["msg"] == "scored" and payload["level"] == "INFO" and payload["latency_ms"] == 3
    assert payload["password"] == REDACTED


# ----------------------------------------------------------------------------- network guard
def test_network_guard_blocks_ollama_and_internet() -> None:
    from tests.conftest import BlockedNetworkError

    for address in (("127.0.0.1", 11434), ("93.184.216.34", 80)):
        with socket.socket() as s, pytest.raises(BlockedNetworkError):
            s.connect(address)


# ----------------------------------------------------------------------------- cli
def test_cli_help_lists_subcommands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    for name in ("generate", "ingest", "train", "retrain", "score-all", "index-policies"):
        assert name in out


def test_cli_missing_module_reports_not_implemented(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    def fake_load(module: str, *names: str):
        raise cli.NotImplementedYet(f"{module} is not implemented yet")

    monkeypatch.setattr(cli, "_load", fake_load)
    assert cli.main(["train"]) == cli.EXIT_NOT_IMPLEMENTED
    assert "not implemented yet" in capsys.readouterr().err


def test_cli_load_distinguishes_missing_fraudintel_module() -> None:
    with pytest.raises(cli.NotImplementedYet):
        cli._load("fraudintel.does_not_exist", "x")
    with pytest.raises(cli.NotImplementedYet):
        cli._load("fraudintel.errors", "no_such_name")
    (cls,) = cli._load("fraudintel.errors", "NotFoundError")
    assert cls is NotFoundError


def test_cli_index_policies_calls_rag_indexer(monkeypatch: pytest.MonkeyPatch, tmp_settings, capsys) -> None:
    calls = {}

    def fake_index_policies(settings, *, rebuild=False):
        calls["settings"], calls["rebuild"] = settings, rebuild
        return {"documents": 1}

    def fake_load(module: str, *names: str):
        assert module == "fraudintel.rag.indexer" and names == ("index_policies",)
        return (fake_index_policies,)

    monkeypatch.setattr(cli, "_load", fake_load)
    assert cli.main(["index-policies", "--rebuild"]) == cli.EXIT_OK
    assert calls == {"settings": tmp_settings, "rebuild": True}
    assert tmp_settings.db_path.is_file()


def test_cli_domain_error_exit_code(capsys) -> None:
    assert cli.main(["ingest", "/nonexistent/file.csv"]) == cli.EXIT_ERROR
    assert "input file not found" in capsys.readouterr().err
