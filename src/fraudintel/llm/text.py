"""Tiny shared text utilities (tokeniser + stop words) for the hashing embedder and BM25."""

from __future__ import annotations

import re

__all__ = ["STOPWORDS", "tokenize"]

_TOKEN_RE = re.compile(r"[a-z0-9]+")

STOPWORDS: frozenset[str] = frozenset(
    """
    a an and are as at be been but by can for from has have if in into is it its may must not of on or
    such that the their then there these this to was were when where which while will with within without
    any all each per than also only should shall do does
    """.split()  # noqa: SIM905 - readable word list
)


def tokenize(text: str, *, keep_stopwords: bool = False) -> list[str]:
    """Lower-case alphanumeric tokens; stop words removed unless ``keep_stopwords``.

    A light suffix strip (plural ``s``) makes "takeovers"/"takeover" and "indicators"/"indicator" match.
    """
    out: list[str] = []
    for tok in _TOKEN_RE.findall(text.lower()):
        if not keep_stopwords and tok in STOPWORDS:
            continue
        if len(tok) > 4 and tok.endswith("s") and not tok.endswith("ss"):
            tok = tok[:-1]
        out.append(tok)
    return out
