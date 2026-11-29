"""Chunking, BM25, vector store, indexer and retriever tests (AC6). Offline: HashingEmbedder only."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest

from fraudintel.llm.base import LLMUnavailableError
from fraudintel.llm.fallback import HashingEmbedder
from fraudintel.rag.chunking import chunk_markdown, parse_markdown, slugify
from fraudintel.rag.indexer import discover_policy_files, index_policies
from fraudintel.rag.lexical import BM25
from fraudintel.rag.retriever import PolicyRetriever
from fraudintel.rag.vector_store import VectorStore
from fraudintel.storage.db import Database
from fraudintel.storage.policy_chunks_repo import PolicyChunksRepo

DOC = """---
title: Front Matter Title
---
# Ignored H1

Intro paragraph before any section.

## 2. Detection Indicators

Indicator text.

### Sub Point

Nested text.

```
## not a heading
```

## Empty Section

## Actions
Do the thing.
"""


# ----------------------------------------------------------------------------- chunking


def test_slugify() -> None:
    assert slugify("2. Detection Indicators") == "detection-indicators"
    assert slugify("A. Scope & Purpose") == "scope-purpose"
    assert slugify("!!!") == "section"


def test_parse_markdown_heading_aware() -> None:
    title, sections = parse_markdown(DOC, "default")
    assert title == "Front Matter Title"
    names = [s for s, _ in sections]
    assert names == ["Overview", "2. Detection Indicators", "2. Detection Indicators > Sub Point", "Actions"]
    sub_body = dict(sections)["2. Detection Indicators > Sub Point"]
    assert "## not a heading" in sub_body  # fenced code heading is not a section


def test_parse_markdown_h1_title_and_default() -> None:
    assert parse_markdown("# My Policy\n\n## A\ntext", "d")[0] == "My Policy"
    assert parse_markdown("## A\ntext", "Default Title")[0] == "Default Title"


def test_chunk_ids_and_size_limits() -> None:
    body = "\n\n".join(f"Paragraph {i} " + ("word " * 60) for i in range(12))
    text = f"# T\n\n## Long Section\n\n{body}\n\n## Short\n\nshort text"
    chunks = chunk_markdown(text, "demo_policy.md", chunk_size=400, overlap=60)
    long_chunks = [c for c in chunks if c.section == "Long Section"]
    assert len(long_chunks) > 1
    assert [c.chunk_id for c in long_chunks] == [
        f"demo_policy#long-section-{i}" for i in range(len(long_chunks))
    ]
    assert all(len(c.text) <= 400 + 60 for c in chunks)
    assert chunks[-1].chunk_id == "demo_policy#short-0"
    assert all(c.source == "demo_policy.md" and c.title == "T" for c in chunks)
    with pytest.raises(ValueError):
        chunk_markdown(text, "x.md", chunk_size=100, overlap=100)


def test_chunk_hard_cut_for_unbroken_text() -> None:
    chunks = chunk_markdown("## S\n\n" + "x" * 2500, "a.md", chunk_size=900, overlap=120)
    assert len(chunks) >= 3
    assert all(len(c.text) <= 1020 for c in chunks)


def test_real_policy_ato_chunk_id_matches_contract() -> None:
    root = Path(__file__).resolve().parents[2] / "data" / "policies"
    text = (root / "account_takeover_policy.md").read_text(encoding="utf-8")
    ids = [c.chunk_id for c in chunk_markdown(text, "account_takeover_policy.md")]
    assert "account_takeover_policy#detection-indicators-0" in ids


# ----------------------------------------------------------------------------- BM25


def test_bm25_ranks_matching_doc_first() -> None:
    bm = BM25(["account takeover new device", "card testing small amounts", "gift cards merchant"])
    top = bm.top_k("account takeover", 3)
    assert top[0][0] == 0
    assert all(s > 0 for _, s in top)
    assert bm.top_k("zebra", 3) == []
    assert BM25([]).top_k("x", 3) == []


# ----------------------------------------------------------------------------- indexer / retriever


@pytest.fixture
def indexed(tmp_settings: Any) -> Any:
    report = index_policies(tmp_settings, embedder=HashingEmbedder(tmp_settings.hashing_embed_dim))
    return report


def _retriever(settings: Any, embedder: Any = "default") -> PolicyRetriever:
    repo = PolicyChunksRepo(Database.from_settings(settings))
    if embedder == "default":
        embedder = HashingEmbedder(settings.hashing_embed_dim)
    return PolicyRetriever(VectorStore(repo), embedder)


def test_index_policies_report_and_idempotency(tmp_settings: Any, indexed: Any) -> None:
    assert indexed.documents == 10
    assert indexed.chunks > 30
    assert indexed.embedder == "hashing-512" and indexed.dim == 512
    assert indexed.written is True
    again = index_policies(tmp_settings, embedder=HashingEmbedder(512))
    assert again.written is False and again.skipped_unchanged == again.chunks
    rebuilt = index_policies(tmp_settings, embedder=HashingEmbedder(512), rebuild=True)
    assert rebuilt.written is True and rebuilt.skipped_unchanged == 0


def test_index_policies_partial_reembed_on_change(tmp_settings: Any, indexed: Any) -> None:
    path = tmp_settings.policies_dir / "card_testing_policy.md"
    path.write_text(
        path.read_text(encoding="utf-8") + "\n\n## 8. Appendix\n\nNew appendix text.\n", encoding="utf-8"
    )
    report = index_policies(tmp_settings, embedder=HashingEmbedder(512))
    assert report.written is True
    assert report.chunks == indexed.chunks + 1
    assert report.skipped_unchanged == indexed.chunks


def test_index_policies_default_embedder_from_settings(tmp_settings: Any) -> None:
    report = index_policies(tmp_settings)  # settings: embedding_provider=hashing
    assert report.embedder == "hashing-512"


def test_index_falls_back_to_hashing_when_embedder_fails(tmp_settings: Any) -> None:
    class Broken:
        name = "ollama:nomic-embed-text"
        dim = 768

        def is_available(self) -> bool:
            return True

        def embed(self, texts: list[str], *, kind: str = "document") -> np.ndarray:
            raise LLMUnavailableError("down")

    report = index_policies(tmp_settings, embedder=Broken())
    assert report.embedder == "hashing-512"
    assert report.chunks > 0


def test_discover_policy_files_allow_list(tmp_settings: Any, tmp_path: Path) -> None:
    pol = tmp_settings.policies_dir
    (pol / "notes.txt").write_text("not markdown", encoding="utf-8")
    (pol / "huge.md").write_text("x" * 300, encoding="utf-8")
    outside = tmp_path / "outside.md"
    outside.write_text("# Outside\n\n## S\nsecret", encoding="utf-8")
    (pol / "link.md").symlink_to(outside)
    files, skipped = discover_policy_files(pol, max_bytes=250)
    names = {f.name for f in files}
    assert "notes.txt" not in names and "huge.md" not in names and "link.md" not in names
    assert any(s.startswith("huge.md") for s in skipped)
    assert any(s.startswith("link.md") for s in skipped)


@pytest.mark.parametrize("mode", ["vector", "lexical"])
def test_account_takeover_query_returns_ato_policy_top3(tmp_settings: Any, indexed: Any, mode: str) -> None:
    """AC6: 'account takeover' retrieves the ATO policy with source names, in both modes."""
    retriever = _retriever(tmp_settings, None if mode == "lexical" else "default")
    hits, used = retriever.search_with_mode("account takeover", k=4)
    assert used == mode
    assert hits, "no evidence returned"
    assert all(h.retrieval_mode == mode for h in hits)
    assert "account_takeover_policy.md" in [h.source for h in hits[:3]]
    top = hits[0]
    assert top.source.endswith(".md") and top.title and top.section and top.text
    assert top.chunk_id.startswith(top.source.removesuffix(".md") + "#")


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("card testing many small transactions", "card_testing_policy.md"),
        ("impossible travel geo velocity", "geo_velocity_policy.md"),
        ("high risk merchant category gift cards", "high_risk_merchant_policy.md"),
        ("suspicious activity report escalation compliance", "escalation_and_sar_policy.md"),
    ],
)
def test_other_patterns_retrieve_their_policy(
    tmp_settings: Any, indexed: Any, query: str, expected: str
) -> None:
    for emb in ("default", None):
        hits = _retriever(tmp_settings, emb).search(query, k=4)
        assert expected in [h.source for h in hits[:3]], (emb, [h.source for h in hits])


def test_retriever_k_clamp_sources_filter_and_empty(tmp_settings: Any, indexed: Any) -> None:
    r = _retriever(tmp_settings)
    assert len(r.search("fraud", k=50)) <= 10
    assert len(r.search("fraud", k=0)) == 1
    only = r.search("customer", k=5, sources=["card_testing_policy.md"])
    assert only and {h.source for h in only} == {"card_testing_policy.md"}
    assert r.search("   ") == []
    info = r.index_info()
    assert info["chunks"] == indexed.chunks and info["embedder"] == "hashing-512"
    assert len(r.list_sources()) == 10


def test_retriever_empty_index_returns_empty(tmp_settings: Any, db: Database) -> None:
    r = _retriever(tmp_settings)
    assert r.search_with_mode("account takeover") == ([], "none")


def test_retriever_dim_mismatch_uses_lexical(tmp_settings: Any, indexed: Any) -> None:
    hits, mode = _retriever(tmp_settings, HashingEmbedder(256)).search_with_mode("account takeover")
    assert mode == "lexical"
    assert "account_takeover_policy.md" in [h.source for h in hits[:3]]


def test_retriever_embed_failure_falls_back_to_lexical(tmp_settings: Any, indexed: Any) -> None:
    class Failing(HashingEmbedder):
        def embed(self, texts: list[str], *, kind: str = "document") -> np.ndarray:
            raise LLMUnavailableError("down")

    hits, mode = _retriever(tmp_settings, Failing(512)).search_with_mode("account takeover")
    assert mode == "lexical" and hits


def test_retriever_picks_up_reindex(tmp_settings: Any, db: Database) -> None:
    r = PolicyRetriever.from_settings(tmp_settings)
    assert r.search("account takeover") == []
    index_policies(tmp_settings, embedder=HashingEmbedder(512))
    hits, mode = r.search_with_mode("account takeover")
    assert mode == "vector" and hits


def test_retriever_from_settings_with_ollama_index_and_ollama_down(tmp_settings: Any) -> None:
    """An index labelled as built by Ollama is searched lexically when Ollama is unreachable (AC9)."""
    repo = PolicyChunksRepo(Database.from_settings(tmp_settings))
    index_policies(tmp_settings, embedder=HashingEmbedder(512))
    rows = repo.rows(with_embeddings=True)
    repo.replace_all(rows, embedder="ollama:nomic-embed-text", dim=512)
    r = PolicyRetriever.from_settings(tmp_settings)
    hits, mode = r.search_with_mode("account takeover")
    assert mode == "lexical"
    assert "account_takeover_policy.md" in [h.source for h in hits[:3]]


# ----------------------------------------------------------------------------- B7 circuit breaker


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _CountingEmbedder(HashingEmbedder):
    def __init__(self, dim: int) -> None:
        super().__init__(dim)
        self.calls = 0
        self.down = True

    def embed(self, texts: list[str], *, kind: str = "document") -> np.ndarray:
        self.calls += 1
        if self.down:
            raise LLMUnavailableError("ollama /api/embed timed out")
        return super().embed(texts, kind=kind)


def test_retriever_circuit_breaker_skips_embedder_during_cooldown(tmp_settings: Any, indexed: Any) -> None:
    clock = _Clock()
    emb = _CountingEmbedder(512)
    repo = PolicyChunksRepo(Database.from_settings(tmp_settings))
    r = PolicyRetriever(VectorStore(repo), emb, breaker_cooldown_s=60, clock=clock)

    hits, mode = r.search_with_mode("account takeover")
    assert mode == "lexical" and hits and emb.calls == 1 and r.breaker_open
    for _ in range(5):  # open breaker: no more waiting on the embedder
        assert r.search_with_mode("account takeover")[1] == "lexical"
    assert emb.calls == 1

    clock.now += 61  # half-open: one probe, still down -> re-trips
    assert r.search_with_mode("account takeover")[1] == "lexical"
    assert emb.calls == 2 and r.breaker_open

    emb.down = False
    clock.now += 61  # recovered: vector search again, breaker closed
    assert r.search_with_mode("account takeover")[1] == "vector"
    assert emb.calls == 3 and not r.breaker_open


def test_retriever_value_error_does_not_trip_breaker(tmp_settings: Any, indexed: Any) -> None:
    class Bad(HashingEmbedder):
        def embed(self, texts: list[str], *, kind: str = "document") -> np.ndarray:
            raise ValueError("bad shape")

    r = _retriever(tmp_settings, Bad(512))
    assert r.search_with_mode("account takeover")[1] == "lexical"
    assert not r.breaker_open


# ----------------------------------------------------------------------------- B11 / B12 indexer


def test_index_empty_or_missing_folder_keeps_existing_index(tmp_settings: Any, indexed: Any) -> None:
    repo = PolicyChunksRepo(Database.from_settings(tmp_settings))
    before = repo.content_hashes()
    for path in tmp_settings.policies_dir.glob("*.md"):
        path.unlink()
    report = index_policies(tmp_settings, embedder=HashingEmbedder(512))
    assert report.written is False and report.chunks == len(before) and report.documents == 0
    assert report.embedder == "hashing-512" and report.dim == 512
    assert repo.content_hashes() == before

    tmp_settings.policies_dir.rmdir()  # missing folder: same behaviour
    assert index_policies(tmp_settings, embedder=HashingEmbedder(512)).written is False
    assert repo.content_hashes() == before

    cleared = index_policies(tmp_settings, embedder=HashingEmbedder(512), rebuild=True)
    assert cleared.written is True and cleared.chunks == 0
    assert repo.content_hashes() == {}


def test_index_dim_taken_from_vectors_when_embedder_dim_unknown(tmp_settings: Any) -> None:
    class UnknownDim:
        """Like an Ollama model not in _KNOWN_DIMS whose dim is never learnt (vectors all reused)."""

        name = "ollama:custom-embed"
        dim = 0

        def __init__(self) -> None:
            self._inner = HashingEmbedder(64)

        def is_available(self) -> bool:
            return True

        def embed(self, texts: list[str], *, kind: str = "document") -> np.ndarray:
            return self._inner.embed(texts, kind=kind)

    report = index_policies(tmp_settings, embedder=UnknownDim())
    assert report.written is True and report.dim == 64
    # second run reuses every stored vector (nothing embedded) and still knows the dim
    path = tmp_settings.policies_dir / "card_testing_policy.md"
    path.write_text(path.read_text(encoding="utf-8") + "\n\n## 9. Extra\n\nExtra text.\n", encoding="utf-8")
    again = index_policies(tmp_settings, embedder=UnknownDim())
    assert again.written is True and again.dim == 64
    assert PolicyChunksRepo(Database.from_settings(tmp_settings)).meta().get("dim") in (64, "64")
