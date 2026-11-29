"""Typed application settings (ARCHITECTURE.md section 7.1).

All settings come from environment variables prefixed ``FRAUDINTEL_`` and from the project's
git-ignored ``.env`` file (environment variables win). Unknown keys are ignored (``extra="ignore"``).

* ``get_settings()`` is cached; call ``reset_settings()`` (alias of ``get_settings.cache_clear()``)
  after changing the environment, e.g. in tests.
* ``FRAUDINTEL_ENV_FILE`` (not a settings field) selects the dotenv file used by ``get_settings()``;
  set it to an empty string or ``none`` to disable dotenv loading (the test suite does this).
* Relative paths are resolved against ``project_root`` (default: the repository root when running
  from a source checkout / editable install, else the current working directory).
* The settings object is frozen; derive variants with ``settings.model_copy(update={...})`` - but
  note ``model_copy`` skips validation, so prefer ``Settings(_env_file=None, **overrides)``.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import Field, SecretStr, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

__all__ = [
    "DEFAULT_ENV_FILE",
    "ENV_FILE_VAR",
    "LOCAL_HOSTS",
    "PROJECT_ROOT",
    "Settings",
    "get_settings",
    "reset_settings",
]

ENV_FILE_VAR = "FRAUDINTEL_ENV_FILE"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _detect_project_root() -> Path:
    candidate = Path(__file__).resolve().parents[2]  # src/fraudintel/config.py -> repo root
    if (candidate / "pyproject.toml").is_file():
        return candidate
    return Path.cwd()


PROJECT_ROOT: Path = _detect_project_root()
DEFAULT_ENV_FILE: Path = PROJECT_ROOT / ".env"

_PATH_FIELDS = (
    "data_dir",
    "db_path",
    "checkpoint_db_path",
    "models_dir",
    "reports_dir",
    "policies_dir",
    "raw_data_path",
)


class Settings(BaseSettings):
    """Every configurable value of the platform. Declared up front so no other module edits this file."""

    model_config = SettingsConfigDict(
        env_prefix="FRAUDINTEL_",
        env_file=str(DEFAULT_ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
        case_sensitive=False,
    )

    # --- General ---------------------------------------------------------------------------
    env: Literal["dev", "test", "prod"] = "dev"
    project_root: Path = Field(default_factory=lambda: PROJECT_ROOT)

    # --- API / auth ------------------------------------------------------------------------
    api_key: SecretStr | None = None
    """Required by the API (it refuses to start if unset). Never log or display it."""
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    api_base_url: str = "http://127.0.0.1:8000/api/v1"
    """Used by the Streamlit UI to reach the API."""
    api_max_page_limit: int = Field(default=500, ge=1)
    ingest_max_records: int = Field(default=5000, ge=1)
    ui_request_timeout_s: float = Field(default=30.0, gt=0)

    # --- Paths (relative -> resolved against project_root) ---------------------------------
    data_dir: Path = Path("data")
    db_path: Path = Path("data/app.db")
    checkpoint_db_path: Path = Path("data/checkpoints.db")
    models_dir: Path = Path("artifacts/models")
    reports_dir: Path = Path("reports/generated")
    policies_dir: Path = Path("data/policies")
    raw_data_path: Path = Path("data/raw/transactions.csv")
    """Default CSV written by ``cli generate`` and read by ``cli ingest``."""

    # --- Synthetic data --------------------------------------------------------------------
    seed: int = Field(default=42, ge=0)
    gen_n_transactions: int = Field(default=20_000, ge=1)
    gen_fraud_rate: float = Field(default=0.03, gt=0, lt=1)

    # --- Model / scoring -------------------------------------------------------------------
    model_backend: Literal["auto", "sklearn", "xgboost"] = "auto"
    risk_medium_threshold: float = Field(default=0.30, gt=0, lt=1)
    """Probability at/above which a transaction is flagged (MEDIUM band starts here)."""
    risk_high_threshold: float = Field(default=0.70, gt=0, lt=1)
    shap_top_k: int = Field(default=5, ge=3, le=30)
    promote_tolerance: float = Field(default=0.01, ge=0, le=1)
    sar_amount_threshold: float = Field(default=10_000.0, gt=0)
    test_fraction: float = Field(default=0.2, gt=0, lt=1)
    """Time-based split: last ``test_fraction`` of rows by timestamp form the test set."""

    # --- LLM / embeddings (local Ollama only) ----------------------------------------------
    llm_provider: Literal["auto", "ollama", "template"] = "auto"
    embedding_provider: Literal["auto", "ollama", "hashing"] = "auto"
    allow_remote_ollama: bool = False
    ollama_base_url: str = "http://localhost:11434"
    ollama_chat_model: str = "llama3.2:3b"
    ollama_embed_model: str = "nomic-embed-text"
    ollama_timeout_s: float = Field(default=60.0, gt=0)
    """httpx read timeout for Ollama calls."""
    ollama_connect_timeout_s: float = Field(default=2.0, gt=0)
    ollama_keep_alive: str = "5m"
    """keep_alive for the chat model."""
    ollama_embed_keep_alive: str = "1m"
    llm_probe_ttl_s: float = Field(default=30.0, ge=0)
    """Cache TTL of the Ollama availability probe in ``llm.factory``."""
    llm_max_retries: int = Field(default=1, ge=0, le=5)
    llm_temperature: float = Field(default=0.0, ge=0, le=2)
    hashing_embed_dim: int = Field(default=512, ge=16, le=8192)

    # --- RAG -------------------------------------------------------------------------------
    rag_top_k: int = Field(default=4, ge=1, le=10)
    rag_max_evidence: int = Field(default=6, ge=1, le=20)
    chunk_size: int = Field(default=900, ge=100)
    """Characters."""
    chunk_overlap: int = Field(default=120, ge=0)
    policy_max_doc_bytes: int = Field(default=200_000, ge=1)

    # --- Logging ---------------------------------------------------------------------------
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_format: Literal["text", "json"] = "text"

    # ------------------------------------------------------------------------- validators
    @field_validator("api_key", mode="before")
    @classmethod
    def _blank_key_is_none(cls, value: Any) -> Any:
        if value is None:
            return None
        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        if isinstance(raw, str) and not raw.strip():
            return None
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_level(cls, value: Any) -> Any:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator(
        "log_format", "env", "model_backend", "llm_provider", "embedding_provider", mode="before"
    )
    @classmethod
    def _lower_choice(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("project_root", mode="after")
    @classmethod
    def _abs_root(cls, value: Path) -> Path:
        return value.expanduser().resolve()

    @field_validator(*_PATH_FIELDS, mode="after")
    @classmethod
    def _resolve_path(cls, value: Path, info: ValidationInfo) -> Path:
        value = value.expanduser()
        if value.is_absolute():
            return value
        root = info.data.get("project_root", PROJECT_ROOT)
        return (Path(root) / value).resolve()

    @field_validator("ollama_chat_model", "ollama_embed_model", mode="after")
    @classmethod
    def _no_cloud_models(cls, value: str) -> str:
        name = value.strip()
        if not name:
            raise ValueError("model name must not be empty")
        if name.endswith("-cloud") or ":cloud" in name or "-cloud:" in name:
            raise ValueError("Ollama cloud model tags are not allowed ($0 policy; local models only)")
        return name

    @model_validator(mode="after")
    def _cross_field_checks(self) -> Settings:
        if self.risk_medium_threshold >= self.risk_high_threshold:
            raise ValueError("risk_medium_threshold must be < risk_high_threshold")
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("chunk_overlap must be < chunk_size")
        parsed = urlparse(self.ollama_base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("ollama_base_url must be an http(s) URL")
        if parsed.hostname not in LOCAL_HOSTS and not self.allow_remote_ollama:
            raise ValueError(
                "ollama_base_url must point to localhost unless FRAUDINTEL_ALLOW_REMOTE_OLLAMA=true"
            )
        return self

    # ------------------------------------------------------------------------- helpers
    @property
    def api_key_value(self) -> str | None:
        """Plain API key for constant-time comparison. Never log the return value."""
        return self.api_key.get_secret_value() if self.api_key is not None else None

    @property
    def is_test(self) -> bool:
        return self.env == "test"

    def ensure_dirs(self) -> None:
        """Create the writable directories (data, models, reports, DB parents). Idempotent."""
        for path in (
            self.data_dir,
            self.models_dir,
            self.reports_dir,
            self.db_path.parent,
            self.checkpoint_db_path.parent,
            self.raw_data_path.parent,
        ):
            path.mkdir(parents=True, exist_ok=True)


def _env_file_from_environ() -> str | None:
    raw = os.environ.get(ENV_FILE_VAR)
    if raw is None:
        return str(DEFAULT_ENV_FILE)
    if raw.strip().lower() in {"", "none", "null", "0", "false"}:
        return None
    return raw


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide cached settings. Use ``reset_settings()`` after changing the environment."""
    return Settings(_env_file=_env_file_from_environ())  # type: ignore[call-arg]


def reset_settings() -> None:
    """Clear the ``get_settings`` cache (tests / reconfiguration)."""
    get_settings.cache_clear()
