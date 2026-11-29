"""Provider protocols shared by the agent and RAG layers (ARCHITECTURE.md section 4.5)."""

from __future__ import annotations

from typing import Any, Literal, Protocol, runtime_checkable

import numpy as np

from fraudintel.errors import ProviderUnavailableError

__all__ = [
    "EmbedKind",
    "EmbeddingProvider",
    "LLMProvider",
    "LLMUnavailableError",
    "l2_normalize",
]

EmbedKind = Literal["document", "query"]


class LLMUnavailableError(ProviderUnavailableError):
    """The LLM / embedding backend is unreachable, timed out or returned an HTTP error."""

    default_code = "llm_unavailable"


@runtime_checkable
class LLMProvider(Protocol):
    """Chat model returning a JSON object. It never gets tools, files, network or DB access."""

    name: str
    """``"ollama:llama3.2:3b"`` or ``"template"``."""

    def is_available(self) -> bool: ...

    def generate_json(
        self, system: str, user: str, schema: dict[str, Any], *, temperature: float = 0.0
    ) -> dict[str, Any]:
        """Return a JSON object matching ``schema``.

        Raises ``LLMUnavailableError`` (transport/timeouts) or ``ValueError`` (malformed output)."""
        ...


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Text embedder. ``embed`` returns an ``(n, dim)`` float32 L2-normalised matrix."""

    name: str
    """``"ollama:nomic-embed-text"`` or ``"hashing-512"`` - recorded in the index metadata."""
    dim: int

    def is_available(self) -> bool: ...

    def embed(self, texts: list[str], *, kind: EmbedKind = "document") -> np.ndarray:
        """``kind`` selects the task prefix for models that need one (nomic: search_document/search_query)."""
        ...


def l2_normalize(matrix: np.ndarray) -> np.ndarray:
    """Row-wise L2 normalisation as float32; all-zero rows stay zero (no division by zero)."""
    arr = np.asarray(matrix, dtype=np.float32)
    if arr.ndim == 1:
        arr = arr.reshape(1, -1)
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (arr / norms).astype(np.float32, copy=False)
