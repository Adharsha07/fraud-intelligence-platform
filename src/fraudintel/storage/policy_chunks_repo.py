"""Policy chunk vectors (``policy_chunks`` + ``index_meta`` tables) for the SQLite/NumPy vector store.

Embeddings are stored as little-endian float32 blobs (expected L2-normalised by the embedder).
An index may be lexical-only: rows with ``embedding=None`` and ``embedder``/``dim`` describing that
(e.g. ``embedder="none", dim=0``); ``load_matrix`` then returns ``None`` for the matrix.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

import numpy as np

from fraudintel.domain.transaction import format_timestamp
from fraudintel.errors import ValidationError
from fraudintel.storage.db import ConnectionSource, use_connection

__all__ = ["ChunkRow", "PolicyChunksRepo", "content_hash"]

_DTYPE = np.dtype("<f4")


def content_hash(text: str) -> str:
    """sha256 hex of the chunk text (used to skip re-embedding unchanged chunks)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True, eq=False)
class ChunkRow:
    """One policy chunk. ``embedding`` is a 1-D float32 vector of length ``dim`` (or ``None``).

    ``content_hash`` defaults to ``content_hash(text)`` when left empty.
    """

    chunk_id: str
    source: str
    title: str
    section: str
    text: str
    content_hash: str = ""
    embedding: np.ndarray | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not self.content_hash:
            object.__setattr__(self, "content_hash", content_hash(self.text))


def _encode(vec: np.ndarray | None, dim: int, chunk_id: str) -> bytes | None:
    if vec is None:
        return None
    arr = np.asarray(vec, dtype=_DTYPE).reshape(-1)
    if arr.shape[0] != dim:
        raise ValidationError(f"embedding for {chunk_id} has dim {arr.shape[0]}, expected {dim}")
    if not np.all(np.isfinite(arr)):
        raise ValidationError(f"embedding for {chunk_id} contains non-finite values")
    return arr.tobytes()


def _decode(blob: bytes | None) -> np.ndarray | None:
    return None if blob is None else np.frombuffer(blob, dtype=_DTYPE).astype(np.float32)


class PolicyChunksRepo:
    def __init__(self, source: ConnectionSource) -> None:
        self._source = source

    def replace_all(self, rows: Sequence[ChunkRow], embedder: str, dim: int) -> None:
        """Atomically replace the whole index with ``rows`` and record ``index_meta``
        (``embedder``, ``dim``, ``indexed_at``, ``n_chunks``). Embeddings must all have length ``dim``.
        Raises ``fraudintel.errors.ValidationError`` on bad dims / duplicate chunk ids."""
        if dim < 0:
            raise ValidationError("dim must be >= 0")
        ids = [r.chunk_id for r in rows]
        if len(set(ids)) != len(ids):
            raise ValidationError("duplicate chunk_id in index rows")
        params = [
            (
                r.chunk_id,
                r.source,
                r.title,
                r.section,
                r.text,
                r.content_hash,
                _encode(r.embedding, dim, r.chunk_id),
                embedder,
                dim,
            )
            for r in rows
        ]
        meta = {
            "embedder": embedder,
            "dim": str(dim),
            "indexed_at": format_timestamp(datetime.now(UTC)),
            "n_chunks": str(len(rows)),
        }
        with use_connection(self._source) as conn:
            conn.execute("DELETE FROM policy_chunks")
            conn.execute("DELETE FROM index_meta")
            conn.executemany(
                "INSERT INTO policy_chunks (chunk_id, source, title, section, text, content_hash, embedding, "
                "embedder, dim) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                params,
            )
            conn.executemany("INSERT INTO index_meta (key, value) VALUES (?, ?)", list(meta.items()))

    def load_matrix(self) -> tuple[list[ChunkRow], np.ndarray | None, str | None]:
        """``(rows, matrix, embedder)``. Rows are in insertion order and returned **without**
        ``embedding`` (the vectors are in ``matrix``, row i <-> rows[i]). ``matrix`` is an
        ``(n, dim)`` float32 array, or ``None`` if the index is empty or any row lacks a vector.
        ``embedder`` is ``None`` when nothing has been indexed."""
        with use_connection(self._source) as conn:
            rows = conn.execute(
                "SELECT chunk_id, source, title, section, text, content_hash, embedding FROM policy_chunks "
                "ORDER BY rowid"
            ).fetchall()
            meta_row = conn.execute("SELECT value FROM index_meta WHERE key = 'embedder'").fetchone()
        embedder = meta_row[0] if meta_row else None
        chunks = [ChunkRow(r[0], r[1], r[2], r[3], r[4], r[5]) for r in rows]
        vectors = [_decode(r[6]) for r in rows]
        if not vectors or any(v is None for v in vectors):
            return chunks, None, embedder
        return chunks, np.vstack(vectors).astype(np.float32, copy=False), embedder

    def rows(self, *, with_embeddings: bool = False) -> list[ChunkRow]:
        """All chunks in insertion order (optionally with their embedding vectors)."""
        chunks, matrix, _ = self.load_matrix()
        if not with_embeddings:
            return chunks
        if matrix is None:
            with use_connection(self._source) as conn:
                blobs = [r[0] for r in conn.execute("SELECT embedding FROM policy_chunks ORDER BY rowid")]
            return [replace(c, embedding=_decode(b)) for c, b in zip(chunks, blobs, strict=True)]
        return [replace(c, embedding=matrix[i]) for i, c in enumerate(chunks)]

    def get(self, chunk_id: str) -> ChunkRow | None:
        with use_connection(self._source) as conn:
            r = conn.execute(
                "SELECT chunk_id, source, title, section, text, content_hash, embedding FROM policy_chunks "
                "WHERE chunk_id = ?",
                (chunk_id,),
            ).fetchone()
        return ChunkRow(r[0], r[1], r[2], r[3], r[4], r[5], _decode(r[6])) if r else None

    def content_hashes(self) -> dict[str, str]:
        """``{chunk_id: content_hash}`` for incremental re-indexing."""
        with use_connection(self._source) as conn:
            return {r[0]: r[1] for r in conn.execute("SELECT chunk_id, content_hash FROM policy_chunks")}

    def meta(self) -> dict[str, Any]:
        """``index_meta`` as a dict: ``embedder`` (str), ``dim`` (int), ``indexed_at`` (str),
        ``n_chunks`` (int). Empty dict if never indexed."""
        with use_connection(self._source) as conn:
            raw = {r[0]: r[1] for r in conn.execute("SELECT key, value FROM index_meta")}
        out: dict[str, Any] = dict(raw)
        for key in ("dim", "n_chunks"):
            if key in out:
                out[key] = int(out[key])
        return out

    def count(self) -> int:
        with use_connection(self._source) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM policy_chunks").fetchone()[0])

    def list_sources(self) -> list[dict[str, Any]]:
        """``[{"source", "title", "n_chunks"}]`` sorted by source (title = first chunk's title)."""
        with use_connection(self._source) as conn:
            rows = conn.execute(
                "SELECT source, (SELECT p2.title FROM policy_chunks p2 WHERE p2.source = p.source "
                "ORDER BY p2.rowid LIMIT 1) AS title, COUNT(*) FROM policy_chunks p "
                "GROUP BY source ORDER BY source"
            ).fetchall()
        return [{"source": r[0], "title": r[1], "n_chunks": int(r[2])} for r in rows]

    def clear(self) -> None:
        """Delete the whole index (chunks + meta)."""
        with use_connection(self._source) as conn:
            conn.execute("DELETE FROM policy_chunks")
            conn.execute("DELETE FROM index_meta")
