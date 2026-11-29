"""Pure-Python BM25 (Okapi) used when the vector index cannot be queried (ARCHITECTURE.md 6.5)."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence

from fraudintel.llm.text import tokenize

__all__ = ["BM25"]


class BM25:
    """Okapi BM25 over pre-supplied documents. ``scores(query)`` returns one float per document."""

    def __init__(self, documents: Sequence[str], *, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self._docs = [Counter(tokenize(d)) for d in documents]
        self._lengths = [sum(c.values()) for c in self._docs]
        self.n_docs = len(self._docs)
        self._avgdl = (sum(self._lengths) / self.n_docs) if self.n_docs else 0.0
        df: Counter[str] = Counter()
        for counts in self._docs:
            df.update(counts.keys())
        # BM25+ style non-negative idf.
        self._idf = {t: math.log(1 + (self.n_docs - n + 0.5) / (n + 0.5)) for t, n in df.items()}

    def scores(self, query: str) -> list[float]:
        terms = tokenize(query)
        out: list[float] = []
        for counts, length in zip(self._docs, self._lengths, strict=True):
            total = 0.0
            norm = self.k1 * (1 - self.b + self.b * (length / self._avgdl if self._avgdl else 0.0))
            for term in terms:
                tf = counts.get(term, 0)
                if tf:
                    total += self._idf[term] * tf * (self.k1 + 1) / (tf + norm)
            out.append(total)
        return out

    def top_k(self, query: str, k: int) -> list[tuple[int, float]]:
        """``[(doc_index, score)]`` for the ``k`` best positive-scoring documents (stable ties)."""
        ranked = sorted(
            ((i, s) for i, s in enumerate(self.scores(query)) if s > 0), key=lambda p: (-p[1], p[0])
        )
        return ranked[: max(0, k)]
