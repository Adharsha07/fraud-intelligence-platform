"""Policy indexer: ``data/policies/*.md`` -> chunks -> embeddings -> ``policy_chunks`` (AC6).

Security (ARCHITECTURE.md 6.7): only regular ``*.md`` files directly inside ``settings.policies_dir``
are read (no URLs/uploads; symlinks escaping the directory are skipped), each capped at
``settings.policy_max_doc_bytes``.

Idempotent: if the chunk ids, content hashes and embedder all match the stored index, nothing is
written. Otherwise unchanged chunks reuse their stored vectors (same embedder) and only new or
changed chunks are embedded, then the index is atomically replaced. ``rebuild=True`` re-embeds all.
If the chosen embedder fails mid-run, indexing falls back to the ``HashingEmbedder`` (warning).

An empty or missing policies folder never wipes an existing index by accident: a warning is logged
and the stored index is kept (``written=False``) unless ``rebuild=True``.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from pydantic import BaseModel, Field

from fraudintel.llm.base import EmbeddingProvider, LLMUnavailableError
from fraudintel.llm.fallback import HashingEmbedder
from fraudintel.rag.chunking import Chunk, chunk_file
from fraudintel.storage.db import init_db
from fraudintel.storage.policy_chunks_repo import ChunkRow, PolicyChunksRepo, content_hash

if TYPE_CHECKING:
    from fraudintel.config import Settings

__all__ = ["IndexReport", "discover_policy_files", "index_policies"]

log = logging.getLogger(__name__)


class IndexReport(BaseModel):
    documents: int
    chunks: int
    embedder: str
    dim: int
    skipped_unchanged: int
    """Chunks whose stored vector was reused (== ``chunks`` when nothing changed)."""
    written: bool = True
    """False when the index was already up to date and nothing was written."""
    skipped_files: list[str] = Field(default_factory=list)


def discover_policy_files(policies_dir: Path, max_bytes: int) -> tuple[list[Path], list[str]]:
    """Allow-listed policy files (sorted) and names of skipped files with reasons."""
    root = policies_dir.resolve()
    files: list[Path] = []
    skipped: list[str] = []
    if not root.is_dir():
        return files, skipped
    for path in sorted(root.glob("*.md")):
        resolved = path.resolve()
        if resolved.parent != root or not resolved.is_file():
            skipped.append(f"{path.name}: outside policies dir or not a regular file")
            continue
        if resolved.stat().st_size > max_bytes:
            skipped.append(f"{path.name}: larger than {max_bytes} bytes")
            continue
        files.append(resolved)
    return files, skipped


def _embed_rows(chunks: list[Chunk], embedder: EmbeddingProvider) -> np.ndarray:
    return embedder.embed([c.embedding_text() for c in chunks], kind="document")


def index_policies(
    settings: Settings, *, embedder: EmbeddingProvider | None = None, rebuild: bool = False
) -> IndexReport:
    """Chunk, embed and store all policy docs. See module docstring for idempotency rules."""
    files, skipped = discover_policy_files(settings.policies_dir, settings.policy_max_doc_bytes)
    for reason in skipped:
        log.warning("Skipping policy file %s", reason)

    chunks: list[Chunk] = []
    for path in files:
        try:
            chunks.extend(chunk_file(path, chunk_size=settings.chunk_size, overlap=settings.chunk_overlap))
        except UnicodeDecodeError:
            skipped.append(f"{path.name}: not UTF-8")
            log.warning("Skipping policy file %s: not UTF-8", path.name)
    files_used = len({c.source for c in chunks})

    if embedder is None:
        from fraudintel.llm.factory import get_embedder

        embedder = get_embedder(settings)
        assert embedder is not None  # indexing mode never returns None

    repo = PolicyChunksRepo(init_db(settings))
    meta = repo.meta()
    stored_hashes = repo.content_hashes()

    if not chunks and not rebuild:
        log.warning(
            "No policy chunks found in %s; keeping the existing index (%d chunks). "
            "Use rebuild=True / --rebuild to clear it.",
            settings.policies_dir.name,
            len(stored_hashes),
        )
        stored_embedder = str(meta.get("embedder") or embedder.name)
        return IndexReport(
            documents=0,
            chunks=len(stored_hashes),
            embedder=stored_embedder,
            dim=int(meta.get("dim", 0) or 0),
            skipped_unchanged=len(stored_hashes),
            written=False,
            skipped_files=skipped,
        )

    new_hashes = {c.chunk_id: content_hash(c.embedding_text()) for c in chunks}
    same_embedder = meta.get("embedder") == embedder.name

    if not rebuild and same_embedder and stored_hashes == new_hashes and chunks:
        log.info("Policy index up to date", extra={"chunks": len(chunks), "embedder": embedder.name})
        return IndexReport(
            documents=files_used,
            chunks=len(chunks),
            embedder=embedder.name,
            dim=int(meta.get("dim", embedder.dim)),
            skipped_unchanged=len(chunks),
            written=False,
            skipped_files=skipped,
        )

    reuse: dict[str, np.ndarray] = {}
    if not rebuild and same_embedder:
        for row in repo.rows(with_embeddings=True):
            if row.embedding is not None and new_hashes.get(row.chunk_id) == row.content_hash:
                reuse[row.chunk_id] = row.embedding
    to_embed = [c for c in chunks if c.chunk_id not in reuse]

    vectors: dict[str, np.ndarray] = dict(reuse)
    if to_embed:
        try:
            matrix = _embed_rows(to_embed, embedder)
        except (LLMUnavailableError, ValueError, OSError) as exc:
            log.warning(
                "Embedder %s failed (%s); re-indexing everything with the HashingEmbedder",
                embedder.name,
                type(exc).__name__,
            )
            embedder = HashingEmbedder(settings.hashing_embed_dim)
            reuse = {}
            to_embed = chunks
            vectors = {}
            matrix = _embed_rows(to_embed, embedder)
        for chunk, vec in zip(to_embed, matrix, strict=True):
            vectors[chunk.chunk_id] = vec

    dim = int(embedder.dim or 0)
    if dim == 0 and vectors:  # e.g. an Ollama model with an unknown dim and only reused vectors
        dim = int(np.asarray(next(iter(vectors.values()))).shape[-1])
    rows = [
        ChunkRow(
            chunk_id=c.chunk_id,
            source=c.source,
            title=c.title,
            section=c.section,
            text=c.text,
            content_hash=new_hashes[c.chunk_id],
            embedding=vectors[c.chunk_id],
        )
        for c in chunks
    ]
    repo.replace_all(rows, embedder=embedder.name, dim=dim)
    report = IndexReport(
        documents=files_used,
        chunks=len(rows),
        embedder=embedder.name,
        dim=dim,
        skipped_unchanged=len(reuse),
        written=True,
        skipped_files=skipped,
    )
    log.info(
        "Policy index written",
        extra={"documents": report.documents, "chunks": report.chunks, "embedder": report.embedder},
    )
    return report
