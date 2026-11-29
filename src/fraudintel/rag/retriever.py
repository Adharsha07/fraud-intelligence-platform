"""``PolicyRetriever``: vector search with an automatic BM25 fallback (ARCHITECTURE.md 4.5, 6.5).

Vector search is used only when the query embedder is the *same* embedder that built the index
(name and dim match). Otherwise - Ollama down, index built with a different embedder, embedding
error - the same chunks are searched with BM25 and a warning is logged (once per cause).

Circuit breaker (B7): when the query embedder is unreachable or times out
(``LLMUnavailableError`` / ``TimeoutError`` / ``OSError``), vector search is skipped for
``breaker_cooldown_s`` seconds (default 60) so every query does not wait for the timeout again.
After the cool-down one query probes the embedder again (half-open); a success closes the breaker.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Literal

from fraudintel.domain.investigation import Evidence
from fraudintel.llm.base import EmbeddingProvider, LLMUnavailableError
from fraudintel.rag.vector_store import IndexSnapshot, VectorStore
from fraudintel.storage.policy_chunks_repo import ChunkRow, PolicyChunksRepo

if TYPE_CHECKING:
    from fraudintel.config import Settings
    from fraudintel.storage.db import ConnectionSource

__all__ = ["DEFAULT_BREAKER_COOLDOWN_S", "MAX_QUERY_CHARS", "PolicyRetriever", "RetrievalMode"]

log = logging.getLogger(__name__)

RetrievalMode = Literal["vector", "lexical", "none"]
MAX_QUERY_CHARS = 2000
_EVIDENCE_TEXT_CAP = 4000
DEFAULT_BREAKER_COOLDOWN_S = 60.0


class PolicyRetriever:
    def __init__(
        self,
        store: VectorStore,
        embedder: EmbeddingProvider | None,
        *,
        embedder_resolver: Callable[[str], EmbeddingProvider | None] | None = None,
        breaker_cooldown_s: float = DEFAULT_BREAKER_COOLDOWN_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``embedder_resolver(index_embedder_name)`` (optional) lets the retriever pick a matching
        query embedder after the index is rebuilt or Ollama comes back (see ``from_settings``).
        ``breaker_cooldown_s``: how long vector search is skipped after the embedder is unreachable."""
        self.store = store
        self.embedder = embedder
        self._resolver = embedder_resolver
        self._lock = threading.Lock()
        self._warned: set[str] = set()
        self.last_mode: RetrievalMode = "none"
        self.breaker_cooldown_s = max(0.0, float(breaker_cooldown_s))
        self._clock = clock
        self._breaker_open_until = 0.0

    # ----------------------------------------------------------------------------- circuit breaker
    @property
    def breaker_open(self) -> bool:
        """True while vector search is suspended after an embedder outage."""
        return self._clock() < self._breaker_open_until

    def _trip_breaker(self, reason: str) -> None:
        with self._lock:
            self._breaker_open_until = self._clock() + self.breaker_cooldown_s
        log.warning("Query embedder unavailable (%s); using BM25 for %.0fs", reason, self.breaker_cooldown_s)

    def _reset_breaker(self) -> None:
        if self._breaker_open_until:
            with self._lock:
                self._breaker_open_until = 0.0

    @classmethod
    def from_settings(cls, settings: Settings, source: ConnectionSource | None = None) -> PolicyRetriever:
        """Build store + query embedder from settings (``source`` defaults to ``Database(db_path)``)."""
        from fraudintel.llm.factory import get_embedder
        from fraudintel.storage.db import Database

        repo = PolicyChunksRepo(source if source is not None else Database.from_settings(settings))
        store = VectorStore(repo)
        index_name = repo.meta().get("embedder")
        embedder = get_embedder(settings, for_index_name=index_name) if index_name else None
        return cls(
            store,
            embedder,
            embedder_resolver=lambda name: get_embedder(settings, for_index_name=name),
        )

    # ----------------------------------------------------------------------------- helpers
    def _warn_once(self, key: str, message: str, *args: object) -> None:
        if key not in self._warned:
            self._warned.add(key)
            log.warning(message, *args)

    def _query_embedder(self, snap: IndexSnapshot) -> EmbeddingProvider | None:
        if snap.matrix is None or not snap.embedder:
            return None
        with self._lock:
            if self._resolver is not None and (self.embedder is None or self.embedder.name != snap.embedder):
                self.embedder = self._resolver(snap.embedder)
            emb = self.embedder
        if emb is None:
            self._warn_once(
                f"none:{snap.embedder}",
                "No query embedder for index embedder %s; using BM25 lexical retrieval",
                snap.embedder,
            )
            return None
        if emb.name != snap.embedder or (emb.dim and snap.dim and emb.dim != snap.dim):
            self._warn_once(
                f"mismatch:{emb.name}:{snap.embedder}",
                "Embedder mismatch (query %s vs index %s); using BM25. Run `index-policies --rebuild`.",
                emb.name,
                snap.embedder,
            )
            return None
        return emb

    @staticmethod
    def _to_evidence(row: ChunkRow, score: float, mode: Literal["vector", "lexical"]) -> Evidence:
        return Evidence(
            chunk_id=row.chunk_id,
            source=row.source,
            title=row.title[:512],
            section=row.section[:512],
            text=row.text[:_EVIDENCE_TEXT_CAP],
            score=round(score, 6),
            retrieval_mode=mode,
        )

    # ----------------------------------------------------------------------------- public API
    def search_with_mode(
        self, query: str, k: int = 4, *, sources: list[str] | None = None
    ) -> tuple[list[Evidence], RetrievalMode]:
        """Like ``search`` but also returns the mode used (``"none"`` for an empty index/query)."""
        query = (query or "").strip()[:MAX_QUERY_CHARS]
        k = max(1, min(10, int(k)))
        snap = self.store.snapshot()
        if snap.is_empty or not query:
            self.last_mode = "none"
            return [], "none"
        emb = None if self.breaker_open else self._query_embedder(snap)
        if emb is not None:
            try:
                qvec = emb.embed([query], kind="query")[0]
            except (LLMUnavailableError, TimeoutError, OSError) as exc:
                self._trip_breaker(type(exc).__name__)
            except ValueError as exc:  # malformed embedding: not an outage, no breaker
                log.warning("Vector retrieval failed (%s); falling back to BM25", type(exc).__name__)
            else:
                self._reset_breaker()
                try:
                    hits = self.store.search_vector(qvec, k, sources=sources)
                except ValueError as exc:
                    log.warning("Vector retrieval failed (%s); falling back to BM25", type(exc).__name__)
                    hits = []
                if hits:
                    self.last_mode = "vector"
                    return [self._to_evidence(r, s, "vector") for r, s in hits], "vector"
                # No chunk with positive similarity (e.g. out-of-vocabulary query with hashing
                # vectors): BM25 may still find an exact-term match.
        hits = self.store.search_lexical(query, k, sources=sources)
        self.last_mode = "lexical"
        return [self._to_evidence(r, s, "lexical") for r, s in hits], "lexical"

    def search(self, query: str, k: int = 4, *, sources: list[str] | None = None) -> list[Evidence]:
        """Top-k policy chunks with source/section citations. ``k`` is clamped to [1, 10];
        an empty index or blank query returns ``[]``."""
        return self.search_with_mode(query, k, sources=sources)[0]

    def list_sources(self) -> list[dict]:
        """``[{"source", "title", "n_chunks"}]`` - convenience passthrough for ``GET /policies``."""
        return self.store.repo.list_sources()

    def index_info(self) -> dict:
        """``{"chunks": int, "embedder": str | None}`` for ``/health``."""
        meta = self.store.repo.meta()
        return {"chunks": int(meta.get("n_chunks", 0) or 0), "embedder": meta.get("embedder")}
