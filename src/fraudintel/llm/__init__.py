"""Local LLM and embedding providers (ARCHITECTURE.md section 4.5, ADR-005/006).

* ``base``     - ``LLMProvider`` / ``EmbeddingProvider`` protocols, ``LLMUnavailableError``.
* ``ollama``   - ``OllamaLLM`` / ``OllamaEmbedder`` over plain httpx (localhost only).
* ``fallback`` - deterministic ``TemplateLLM`` and ``HashingEmbedder`` (offline, used in tests).
* ``factory``  - ``get_llm()`` / ``get_embedder()`` with a cached health probe and fallback.
"""

from fraudintel.llm.base import EmbeddingProvider, LLMProvider, LLMUnavailableError

__all__ = ["EmbeddingProvider", "LLMProvider", "LLMUnavailableError"]
