"""Provider selection with a cached health probe (ARCHITECTURE.md sections 4.5 and 6.5).

``provider="auto"``: use Ollama if the server answers ``/api/tags`` within the connect timeout and
the configured model is already pulled; otherwise fall back (warning logged). Probe results are
cached per ``(base_url, model)`` for ``settings.llm_probe_ttl_s`` seconds.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import TYPE_CHECKING

from fraudintel.llm.base import EmbeddingProvider, LLMProvider
from fraudintel.llm.fallback import HashingEmbedder, TemplateLLM
from fraudintel.llm.ollama import OllamaEmbedder, OllamaLLM

if TYPE_CHECKING:
    from fraudintel.config import Settings

__all__ = ["clear_probe_cache", "get_embedder", "get_llm", "probe"]

log = logging.getLogger(__name__)

_probe_cache: dict[tuple[str, str], tuple[float, bool]] = {}
_probe_lock = threading.Lock()


def clear_probe_cache() -> None:
    with _probe_lock:
        _probe_cache.clear()


def probe(provider: OllamaLLM | OllamaEmbedder, ttl_s: float) -> bool:
    """Cached ``provider.is_available()``."""
    key = (provider.base_url, provider.model)
    now = time.monotonic()
    with _probe_lock:
        cached = _probe_cache.get(key)
        if cached is not None and now - cached[0] < ttl_s:
            return cached[1]
    available = provider.is_available()
    with _probe_lock:
        _probe_cache[key] = (now, available)
    return available


def get_llm(settings: Settings) -> LLMProvider:
    """``template`` -> TemplateLLM; ``ollama`` -> OllamaLLM (graph nodes still fall back per call);
    ``auto`` -> OllamaLLM if reachable with the model pulled, else TemplateLLM."""
    if settings.llm_provider == "template":
        return TemplateLLM()
    ollama = OllamaLLM.from_settings(settings)
    if settings.llm_provider == "ollama":
        return ollama
    if probe(ollama, settings.llm_probe_ttl_s):
        return ollama
    ollama.close()  # the probe may have opened a pooled client on this throwaway instance
    log.warning(
        "Ollama chat model unavailable; using deterministic TemplateLLM",
        extra={"model": settings.ollama_chat_model},
    )
    return TemplateLLM()


def get_embedder(settings: Settings, *, for_index_name: str | None = None) -> EmbeddingProvider | None:
    """Embedder for indexing (``for_index_name=None``) or for querying an existing index.

    * Indexing: ``hashing`` -> HashingEmbedder; ``ollama`` -> OllamaEmbedder; ``auto`` -> Ollama if
      reachable else HashingEmbedder (logged loudly). Never returns ``None``.
    * Querying (``for_index_name`` = the index's recorded embedder name): returns an embedder that
      produces vectors in the same space, or ``None`` (-> the retriever uses BM25). An Ollama index is
      only queried with Ollama when the provider setting is not ``hashing`` and Ollama is reachable.
    """
    hashing = HashingEmbedder(settings.hashing_embed_dim)
    if for_index_name is not None:
        if for_index_name.startswith("hashing-"):
            try:
                dim = int(for_index_name.removeprefix("hashing-"))
            except ValueError:
                return None
            return HashingEmbedder(dim) if dim >= 16 else None
        if for_index_name.startswith("ollama:") and settings.embedding_provider != "hashing":
            model = for_index_name.removeprefix("ollama:")
            emb = OllamaEmbedder.from_settings(settings)
            if model != emb.model:
                emb = OllamaEmbedder(
                    base_url=settings.ollama_base_url,
                    model=model,
                    timeout_s=settings.ollama_timeout_s,
                    connect_timeout_s=settings.ollama_connect_timeout_s,
                    keep_alive=settings.ollama_embed_keep_alive,
                    allow_remote=settings.allow_remote_ollama,
                )
            if probe(emb, settings.llm_probe_ttl_s):
                return emb
            log.warning(
                "Index was built with %s but it is unavailable; retrieval will use BM25", for_index_name
            )
        return None

    if settings.embedding_provider == "hashing":
        return hashing
    ollama = OllamaEmbedder.from_settings(settings)
    if settings.embedding_provider == "ollama":
        return ollama
    if probe(ollama, settings.llm_probe_ttl_s):
        return ollama
    ollama.close()  # the probe may have opened a pooled client on this throwaway instance
    log.warning(
        "Ollama embedding model unavailable; falling back to the HashingEmbedder (lower retrieval quality)",
        extra={"model": settings.ollama_embed_model},
    )
    return hashing
