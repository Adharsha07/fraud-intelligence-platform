from __future__ import annotations

import numpy as np
import pytest

from fraudintel.errors import ValidationError
from fraudintel.storage.policy_chunks_repo import ChunkRow, PolicyChunksRepo, content_hash


def _rows(dim: int | None = 4) -> list[ChunkRow]:
    rng = np.random.default_rng(0)
    out = []
    for i, (src, title) in enumerate(
        [("a_policy.md", "A Policy"), ("a_policy.md", "A Policy"), ("b_policy.md", "B Policy")]
    ):
        vec = None
        if dim:
            v = rng.normal(size=dim)
            vec = v / np.linalg.norm(v)
        out.append(ChunkRow(f"{src[:-3]}#sec-{i}", src, title, f"Section {i}", f"text {i}", embedding=vec))
    return out


def test_empty_index(chunks_repo: PolicyChunksRepo) -> None:
    rows, matrix, embedder = chunks_repo.load_matrix()
    assert rows == [] and matrix is None and embedder is None
    assert chunks_repo.meta() == {} and chunks_repo.count() == 0 and chunks_repo.list_sources() == []


def test_replace_all_and_load_matrix_round_trip(chunks_repo: PolicyChunksRepo) -> None:
    rows = _rows()
    chunks_repo.replace_all(rows, embedder="hashing-4", dim=4)
    loaded, matrix, embedder = chunks_repo.load_matrix()
    assert embedder == "hashing-4"
    assert [r.chunk_id for r in loaded] == [r.chunk_id for r in rows]
    assert all(r.embedding is None for r in loaded)
    assert loaded[0].content_hash == content_hash("text 0")
    assert matrix is not None and matrix.dtype == np.float32 and matrix.shape == (3, 4)
    np.testing.assert_allclose(matrix, np.vstack([r.embedding for r in rows]).astype(np.float32))
    meta = chunks_repo.meta()
    assert (
        meta["embedder"] == "hashing-4" and meta["dim"] == 4 and meta["n_chunks"] == 3 and meta["indexed_at"]
    )
    assert chunks_repo.list_sources() == [
        {"source": "a_policy.md", "title": "A Policy", "n_chunks": 2},
        {"source": "b_policy.md", "title": "B Policy", "n_chunks": 1},
    ]
    got = chunks_repo.get(rows[2].chunk_id)
    assert got is not None and got.embedding is not None and got.embedding.shape == (4,)
    assert set(chunks_repo.content_hashes()) == {r.chunk_id for r in rows}
    assert all(r.embedding is not None for r in chunks_repo.rows(with_embeddings=True))


def test_replace_all_replaces_previous_index(chunks_repo: PolicyChunksRepo) -> None:
    chunks_repo.replace_all(_rows(), embedder="hashing-4", dim=4)
    chunks_repo.replace_all(_rows(8)[:1], embedder="ollama:nomic-embed-text", dim=8)
    rows, matrix, embedder = chunks_repo.load_matrix()
    assert len(rows) == 1 and matrix is not None and matrix.shape == (1, 8)
    assert embedder == "ollama:nomic-embed-text"
    chunks_repo.clear()
    assert chunks_repo.count() == 0 and chunks_repo.meta() == {}


def test_lexical_only_index(chunks_repo: PolicyChunksRepo) -> None:
    chunks_repo.replace_all(_rows(None), embedder="none", dim=0)
    rows, matrix, embedder = chunks_repo.load_matrix()
    assert len(rows) == 3 and matrix is None and embedder == "none"


def test_dimension_mismatch_rejected_and_index_untouched(chunks_repo: PolicyChunksRepo) -> None:
    chunks_repo.replace_all(_rows(), embedder="hashing-4", dim=4)
    with pytest.raises(ValidationError):
        chunks_repo.replace_all(_rows(4), embedder="x", dim=5)
    with pytest.raises(ValidationError):
        chunks_repo.replace_all([*_rows(), _rows()[0]], embedder="x", dim=4)
    assert chunks_repo.count() == 3 and chunks_repo.meta()["embedder"] == "hashing-4"
