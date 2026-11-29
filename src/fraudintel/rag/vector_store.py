"""SQLite-backed NumPy brute-force cosine store (ADR-003) over eng-a's ``PolicyChunksRepo``.

The index is loaded once into memory and transparently reloaded when ``index_meta.indexed_at``
changes (e.g. ``index-policies`` ran while the API was up). The corpus is < 500 chunks, so a
matrix-vector product is microseconds.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

import numpy as np

from fraudintel.rag.lexical import BM25
from fraudintel.storage.policy_chunks_repo import ChunkRow, PolicyChunksRepo

__all__ = ["IndexSnapshot", "VectorStore"]


@dataclass(frozen=True)
class IndexSnapshot:
    rows: list[ChunkRow]
    matrix: np.ndarray | None
    embedder: str | None
    dim: int
    indexed_at: str | None
    bm25: BM25

    @property
    def is_empty(self) -> bool:
        return not self.rows


def _lexical_text(row: ChunkRow) -> str:
    return f"{row.title}\n{row.section}\n{row.text}"


class VectorStore:
    def __init__(self, repo: PolicyChunksRepo) -> None:
        self.repo = repo
        self._lock = threading.Lock()
        self._snapshot: IndexSnapshot | None = None

    def snapshot(self) -> IndexSnapshot:
        """Current in-memory index; reloaded if the DB index changed since the last load."""
        meta = self.repo.meta()
        indexed_at = meta.get("indexed_at")
        with self._lock:
            snap = self._snapshot
            if snap is not None and snap.indexed_at == indexed_at:
                return snap
            rows, matrix, embedder = self.repo.load_matrix()
            snap = IndexSnapshot(
                rows=rows,
                matrix=matrix,
                embedder=embedder,
                dim=int(meta.get("dim", 0) or 0),
                indexed_at=indexed_at,
                bm25=BM25([_lexical_text(r) for r in rows]),
            )
            self._snapshot = snap
            return snap

    def refresh(self) -> None:
        with self._lock:
            self._snapshot = None

    @staticmethod
    def _source_mask(snap: IndexSnapshot, sources: list[str] | None) -> np.ndarray:
        if not sources:
            return np.ones(len(snap.rows), dtype=bool)
        wanted = set(sources)
        return np.array([r.source in wanted for r in snap.rows], dtype=bool)

    def search_vector(
        self, query_vec: np.ndarray, k: int, *, sources: list[str] | None = None
    ) -> list[tuple[ChunkRow, float]]:
        """Cosine top-k (vectors are L2-normalised). Empty list if no matrix or dim mismatch."""
        snap = self.snapshot()
        if snap.matrix is None or snap.is_empty:
            return []
        q = np.asarray(query_vec, dtype=np.float32).reshape(-1)
        if q.shape[0] != snap.matrix.shape[1]:
            return []
        sims = snap.matrix @ q
        sims = np.where(self._source_mask(snap, sources), sims, -np.inf)
        order = np.argsort(-sims, kind="stable")
        out: list[tuple[ChunkRow, float]] = []
        for idx in order[:k]:
            if not np.isfinite(sims[idx]) or sims[idx] <= 0:
                break
            out.append((snap.rows[int(idx)], float(sims[idx])))
        return out

    def search_lexical(
        self, query: str, k: int, *, sources: list[str] | None = None
    ) -> list[tuple[ChunkRow, float]]:
        snap = self.snapshot()
        if snap.is_empty:
            return []
        mask = self._source_mask(snap, sources)
        ranked = [(i, s) for i, s in snap.bm25.top_k(query, len(snap.rows)) if mask[i]]
        return [(snap.rows[i], float(s)) for i, s in ranked[:k]]
