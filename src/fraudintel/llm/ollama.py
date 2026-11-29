"""Ollama chat + embedding providers over plain httpx (ADR-006).

* Only ``localhost`` / ``127.0.0.1`` / ``::1`` base URLs are accepted unless ``allow_remote=True``
  (mirrors ``Settings.allow_remote_ollama``). Cloud model tags are rejected by ``Settings``.
* ``/api/chat`` is called with ``format=<JSON schema>``, ``stream=false`` and
  ``options={"temperature": 0, "seed": 42}`` for reproducible structured output.
* ``/api/embed`` uses the nomic task prefixes ``search_document: `` / ``search_query: ``.
* Prompts and responses are never logged - only model name, sizes, latency and failure reasons.
* Nothing here pulls or loads extra models; the model must already be present in Ollama.
* Each provider reuses one ``httpx.Client`` (created lazily, closed by ``close()`` / ``with``).
  POSTs are retried once, only on connect errors or HTTP 5xx; timeouts are never retried.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import httpx
import numpy as np

from fraudintel.llm.base import EmbedKind, LLMUnavailableError, l2_normalize

if TYPE_CHECKING:
    from fraudintel.config import Settings

__all__ = [
    "LOCAL_HOSTS",
    "NOMIC_DOCUMENT_PREFIX",
    "NOMIC_QUERY_PREFIX",
    "OllamaEmbedder",
    "OllamaLLM",
    "check_local_url",
    "model_present",
]

log = logging.getLogger(__name__)

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
NOMIC_DOCUMENT_PREFIX = "search_document: "
NOMIC_QUERY_PREFIX = "search_query: "
_KNOWN_DIMS = {"nomic-embed-text": 768}
_EMBED_BATCH = 32
_MAX_RESPONSE_CHARS = 100_000
_POST_ATTEMPTS = 2
"""One retry, only for connect errors / HTTP 5xx (B9)."""
_RETRY_BACKOFF_S = 0.2


def check_local_url(base_url: str, *, allow_remote: bool = False) -> str:
    """Validate and normalise ``base_url`` (no trailing slash). Raises ``ValueError`` for
    non-http(s) URLs or non-local hosts unless ``allow_remote``."""
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Ollama base URL must be an http(s) URL")
    if parsed.hostname not in LOCAL_HOSTS and not allow_remote:
        raise ValueError("Ollama base URL must be localhost (set allow_remote_ollama to override)")
    return base_url.rstrip("/")


def model_present(tags_payload: Any, model: str) -> bool:
    """True if ``model`` (``"name"`` or ``"name:tag"``) appears in an ``/api/tags`` response.
    Any non-object payload (list, string, null) means "not present"."""
    if not isinstance(tags_payload, dict):
        return False
    models = tags_payload.get("models")
    if not isinstance(models, list):
        return False
    wanted = {model} if ":" in model else {model, f"{model}:latest"}
    for entry in models:
        if not isinstance(entry, dict):
            continue
        if entry.get("name") in wanted or entry.get("model") in wanted:
            return True
    return False


class _OllamaBase:
    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout_s: float,
        connect_timeout_s: float,
        keep_alive: str,
        allow_remote: bool = False,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = check_local_url(base_url, allow_remote=allow_remote)
        self.model = model
        self.keep_alive = keep_alive
        self._timeout = httpx.Timeout(timeout_s, connect=connect_timeout_s)
        self._probe_timeout = httpx.Timeout(connect_timeout_s, connect=connect_timeout_s)
        self._transport = transport
        self._http: httpx.Client | None = None
        self._http_lock = threading.Lock()

    # ----------------------------------------------------------------------------- client lifecycle
    def _client(self) -> httpx.Client:
        """The shared client (thread-safe connection pool), created on first use."""
        with self._http_lock:
            if self._http is None or self._http.is_closed:
                # trust_env=False: never route localhost traffic through a proxy from the environment.
                self._http = httpx.Client(timeout=self._timeout, transport=self._transport, trust_env=False)
            return self._http

    def close(self) -> None:
        """Close the pooled HTTP client (safe to call repeatedly; a later call reopens lazily)."""
        with self._http_lock:
            client, self._http = self._http, None
        if client is not None:
            client.close()

    def __enter__(self) -> Any:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ----------------------------------------------------------------------------- HTTP
    def is_available(self) -> bool:
        """Short health probe: server reachable and the model already pulled (no retry)."""
        try:
            resp = self._client().get(f"{self.base_url}/api/tags", timeout=self._probe_timeout)
            resp.raise_for_status()
            return model_present(resp.json(), self.model)
        except (httpx.HTTPError, ValueError, OSError) as exc:
            log.debug("ollama probe failed", extra={"model": self.model, "reason": type(exc).__name__})
            return False

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        resp: httpx.Response | None = None
        for attempt in range(1, _POST_ATTEMPTS + 1):
            last = attempt == _POST_ATTEMPTS
            try:
                resp = self._client().post(url, json=payload)
            except httpx.TimeoutException as exc:  # includes ConnectTimeout: never retried
                raise LLMUnavailableError(f"ollama {path} timed out") from exc
            except httpx.ConnectError as exc:
                if not last:
                    log.debug("ollama connect failed; retrying once", extra={"path": path})
                    time.sleep(_RETRY_BACKOFF_S)
                    continue
                raise LLMUnavailableError(f"ollama {path} unreachable: {type(exc).__name__}") from exc
            except (httpx.HTTPError, OSError) as exc:
                raise LLMUnavailableError(f"ollama {path} unreachable: {type(exc).__name__}") from exc
            if resp.status_code >= 500 and not last:
                log.debug(
                    "ollama returned 5xx; retrying once", extra={"path": path, "status": resp.status_code}
                )
                time.sleep(_RETRY_BACKOFF_S)
                continue
            break
        assert resp is not None
        if resp.status_code >= 400:
            raise LLMUnavailableError(f"ollama {path} returned HTTP {resp.status_code}")
        try:
            body = resp.json()
        except ValueError as exc:
            raise ValueError(f"ollama {path} returned non-JSON body") from exc
        if not isinstance(body, dict):
            raise ValueError(f"ollama {path} returned a non-object body")
        return body


class OllamaLLM(_OllamaBase):
    """``LLMProvider`` backed by ``POST /api/chat`` with JSON-schema structured output."""

    def __init__(
        self,
        *,
        base_url: str = "http://localhost:11434",
        model: str = "llama3.2:3b",
        timeout_s: float = 60.0,
        connect_timeout_s: float = 2.0,
        keep_alive: str = "5m",
        seed: int = 42,
        allow_remote: bool = False,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(
            base_url=base_url,
            model=model,
            timeout_s=timeout_s,
            connect_timeout_s=connect_timeout_s,
            keep_alive=keep_alive,
            allow_remote=allow_remote,
            transport=transport,
        )
        self.seed = seed
        self.name = f"ollama:{model}"

    @classmethod
    def from_settings(cls, settings: Settings, **kwargs: Any) -> OllamaLLM:
        return cls(
            base_url=settings.ollama_base_url,
            model=settings.ollama_chat_model,
            timeout_s=settings.ollama_timeout_s,
            connect_timeout_s=settings.ollama_connect_timeout_s,
            keep_alive=settings.ollama_keep_alive,
            seed=settings.seed,
            allow_remote=settings.allow_remote_ollama,
            **kwargs,
        )

    def generate_json(
        self, system: str, user: str, schema: dict[str, Any], *, temperature: float = 0.0
    ) -> dict[str, Any]:
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "format": schema,
            "stream": False,
            "options": {"temperature": temperature, "seed": self.seed},
            "keep_alive": self.keep_alive,
        }
        started = time.perf_counter()
        body = self._post("/api/chat", payload)
        latency_ms = round((time.perf_counter() - started) * 1000)
        message = body.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ValueError("ollama chat response has no message content")
        if len(content) > _MAX_RESPONSE_CHARS:
            raise ValueError("ollama chat response too large")
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise ValueError("ollama chat response is not valid JSON") from exc
        if not isinstance(data, dict):
            raise ValueError("ollama chat response JSON is not an object")
        log.info(
            "llm call ok",
            extra={"model": self.model, "latency_ms": latency_ms, "response_chars": len(content)},
        )
        return data


class OllamaEmbedder(_OllamaBase):
    """``EmbeddingProvider`` backed by ``POST /api/embed``. Vectors are L2-normalised float32."""

    def __init__(
        self,
        *,
        base_url: str = "http://localhost:11434",
        model: str = "nomic-embed-text",
        timeout_s: float = 60.0,
        connect_timeout_s: float = 2.0,
        keep_alive: str = "1m",
        dim: int | None = None,
        allow_remote: bool = False,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(
            base_url=base_url,
            model=model,
            timeout_s=timeout_s,
            connect_timeout_s=connect_timeout_s,
            keep_alive=keep_alive,
            allow_remote=allow_remote,
            transport=transport,
        )
        self.name = f"ollama:{model}"
        base_name = model.split(":", 1)[0]
        self.dim = dim if dim is not None else _KNOWN_DIMS.get(base_name, 0)
        """0 until the first call for unknown models; updated from the first response."""
        self._nomic = base_name.startswith("nomic-embed")

    @classmethod
    def from_settings(cls, settings: Settings, **kwargs: Any) -> OllamaEmbedder:
        return cls(
            base_url=settings.ollama_base_url,
            model=settings.ollama_embed_model,
            timeout_s=settings.ollama_timeout_s,
            connect_timeout_s=settings.ollama_connect_timeout_s,
            keep_alive=settings.ollama_embed_keep_alive,
            allow_remote=settings.allow_remote_ollama,
            **kwargs,
        )

    def _prefix(self, kind: EmbedKind) -> str:
        if not self._nomic:
            return ""
        return NOMIC_QUERY_PREFIX if kind == "query" else NOMIC_DOCUMENT_PREFIX

    def embed(self, texts: list[str], *, kind: EmbedKind = "document") -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        prefix = self._prefix(kind)
        parts: list[np.ndarray] = []
        for start in range(0, len(texts), _EMBED_BATCH):
            batch = [prefix + t for t in texts[start : start + _EMBED_BATCH]]
            body = self._post(
                "/api/embed", {"model": self.model, "input": batch, "keep_alive": self.keep_alive}
            )
            vectors = body.get("embeddings")
            if not isinstance(vectors, list) or len(vectors) != len(batch):
                raise ValueError("ollama embed response has the wrong number of embeddings")
            try:
                arr = np.asarray(vectors, dtype=np.float32)
            except (TypeError, ValueError) as exc:
                raise ValueError("ollama embed response is not numeric") from exc
            if arr.ndim != 2 or not np.all(np.isfinite(arr)):
                raise ValueError("ollama embed response has a bad shape or non-finite values")
            parts.append(arr)
        matrix = np.vstack(parts)
        if self.dim and matrix.shape[1] != self.dim:
            raise ValueError(f"ollama embedding dim {matrix.shape[1]} != expected {self.dim}")
        self.dim = int(matrix.shape[1])
        return l2_normalize(matrix)
