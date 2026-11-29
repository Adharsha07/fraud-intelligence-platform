"""Domain exception hierarchy (ARCHITECTURE.md sections 4.7 and 7.3).

Every exception carries a short, safe ``message`` (returned to API clients as ``detail``) and a
stable machine-readable ``code`` (returned as ``code``). ``context`` holds optional structured data
(e.g. the id of an already-active investigation on a 409) and must never contain secrets.

HTTP mapping (implemented centrally in ``fraudintel.api.errors``):

=============================  ======  ========================
Exception                      Status  code
=============================  ======  ========================
NotFoundError                  404     ``not_found``
ConflictError                  409     ``conflict``
ValidationError                422     ``validation_error``
ModelNotTrainedError           503     ``model_not_trained``
IndexNotBuiltError             503     ``index_not_built``
ProviderUnavailableError       503     ``provider_unavailable``
ConfigurationError             500     ``configuration_error``
StorageError                   500     ``storage_error``
FraudIntelError (other)        500     ``internal_error``
=============================  ======  ========================
"""

from __future__ import annotations

from typing import Any, ClassVar

__all__ = [
    "ConfigurationError",
    "ConflictError",
    "FraudIntelError",
    "IndexNotBuiltError",
    "ModelNotTrainedError",
    "NotFoundError",
    "ProviderUnavailableError",
    "StorageError",
    "ValidationError",
]


class FraudIntelError(Exception):
    """Base class of all domain errors raised by ``fraudintel``."""

    default_code: ClassVar[str] = "internal_error"
    http_status: ClassVar[int] = 500

    def __init__(
        self, message: str = "", *, code: str | None = None, context: dict[str, Any] | None = None
    ) -> None:
        self.message = message or self.__class__.__name__
        self.code = code or self.default_code
        self.context: dict[str, Any] = dict(context or {})
        super().__init__(self.message)

    def __str__(self) -> str:
        return self.message


class NotFoundError(FraudIntelError):
    """A requested entity (transaction, investigation, model version, ...) does not exist."""

    default_code = "not_found"
    http_status = 404


class ConflictError(FraudIntelError):
    """The request conflicts with current state (e.g. investigation not awaiting approval,
    or an active investigation already exists - its id goes in ``context["investigation_id"]``)."""

    default_code = "conflict"
    http_status = 409


class ValidationError(FraudIntelError):
    """Domain-level validation failure (distinct from ``pydantic.ValidationError``)."""

    default_code = "validation_error"
    http_status = 422


class ModelNotTrainedError(FraudIntelError):
    """No trained / promoted model version is available for scoring."""

    default_code = "model_not_trained"
    http_status = 503


class IndexNotBuiltError(FraudIntelError):
    """The policy index has not been built (run ``index-policies``)."""

    default_code = "index_not_built"
    http_status = 503


class ProviderUnavailableError(FraudIntelError):
    """An external local provider (Ollama chat / embeddings) is unreachable or misbehaving.

    Normally caught by the provider factory / graph nodes, which fall back to deterministic
    providers; it should rarely reach the API."""

    default_code = "provider_unavailable"
    http_status = 503


class ConfigurationError(FraudIntelError):
    """Invalid or missing configuration (e.g. API key not set when starting the API)."""

    default_code = "configuration_error"
    http_status = 500


class StorageError(FraudIntelError):
    """Unexpected persistence failure (wraps ``sqlite3`` errors that are not not-found/conflict)."""

    default_code = "storage_error"
    http_status = 500
