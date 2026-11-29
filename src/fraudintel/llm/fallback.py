"""Deterministic offline providers (ADR-005): ``TemplateLLM`` and ``HashingEmbedder``.

``TemplateLLM`` is a drop-in ``LLMProvider``: it reads the structured ``<facts>{json}</facts>`` block
that ``agent.prompts.build_user_prompt`` always includes and renders a fixed-template narrative from
it. It never reads the fenced evidence *text* (untrusted), only ids/titles/sections listed in facts.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import re
from typing import Any

import numpy as np

from fraudintel.llm.base import EmbedKind, l2_normalize
from fraudintel.llm.text import tokenize

__all__ = [
    "SUMMARY_MAX_CHARS",
    "HashingEmbedder",
    "TemplateLLM",
    "extract_facts",
    "template_narrative",
]

SUMMARY_MAX_CHARS = 1200
_MAX_FACTORS = 6
_MAX_CITED = 6
_FACTS_RE = re.compile(r"<facts>\s*(\{.*?\})\s*</facts>", re.DOTALL)


# --------------------------------------------------------------------------- embeddings


class HashingEmbedder:
    """Feature-hashing bag of words (unigrams + bigrams, sub-linear tf, signed buckets).

    Deterministic across processes (blake2b, not Python's salted ``hash``), dependency-free and
    always available. Quality is lexical, which is sufficient for the small policy corpus.
    """

    def __init__(self, dim: int = 512) -> None:
        if dim < 16:
            raise ValueError("dim must be >= 16")
        self.dim = dim
        self.name = f"hashing-{dim}"

    def is_available(self) -> bool:
        return True

    def _bucket(self, feature: str) -> tuple[int, float]:
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        value = int.from_bytes(digest, "little")
        return value % self.dim, (1.0 if (value >> 63) & 1 == 0 else -1.0)

    def _vector(self, text: str) -> np.ndarray:
        tokens = tokenize(text)
        features = tokens + [f"{a}_{b}" for a, b in itertools.pairwise(tokens)]
        counts: dict[str, int] = {}
        for feat in features:
            counts[feat] = counts.get(feat, 0) + 1
        vec = np.zeros(self.dim, dtype=np.float32)
        for feat, count in counts.items():
            idx, sign = self._bucket(feat)
            vec[idx] += sign * (1.0 + math.log(count))
        return vec

    def embed(self, texts: list[str], *, kind: EmbedKind = "document") -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        return l2_normalize(np.vstack([self._vector(t) for t in texts]))


# --------------------------------------------------------------------------- template LLM


def extract_facts(user_prompt: str) -> dict[str, Any]:
    """Parse the first ``<facts>{...}</facts>`` JSON block of a prompt (``{}`` if absent/invalid)."""
    match = _FACTS_RE.search(user_prompt)
    if not match:
        return {}
    try:
        data = json.loads(match.group(1))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _humanise(value: Any) -> str:
    return str(value).replace("_", " ")


def _fmt_amount(value: Any) -> str:
    try:
        return f"{float(value):,.2f}"
    except (TypeError, ValueError):
        return str(value)


def template_narrative(facts: dict[str, Any]) -> dict[str, Any]:
    """Deterministic narrative ``{summary, risk_factors, cited_chunk_ids}`` from structured facts."""
    txn = facts.get("transaction") or {}
    score = facts.get("score") or {}
    history = facts.get("history") or {}
    drivers = [d for d in facts.get("drivers") or [] if isinstance(d, dict)]
    patterns = [str(p) for p in facts.get("suspected_patterns") or []]
    evidence = [e for e in facts.get("evidence") or [] if isinstance(e, dict)]
    action = facts.get("recommended_action")

    sentences: list[str] = []
    if txn:
        sentences.append(
            f"Transaction {txn.get('transaction_id', 'unknown')} of {_fmt_amount(txn.get('amount'))} "
            f"{txn.get('currency', '')} at a {_humanise(txn.get('merchant_category', 'unknown'))} merchant "
            f"via {_humanise(txn.get('channel', 'unknown'))} in {txn.get('country', '??')} "
            f"on {txn.get('timestamp', 'unknown date')}."
        )
    if score:
        try:
            prob = f"{float(score.get('probability', 0.0)):.2f}"
        except (TypeError, ValueError):
            prob = "n/a"
        sentences.append(
            f"The fraud model ({score.get('model_version', 'unknown version')}) scored it {prob}, "
            f"which is in the {score.get('risk_band', 'unknown')} risk band."
        )
    positive = [d for d in drivers if _as_float(d.get("contribution")) > 0]
    if positive:
        listed = "; ".join(str(d.get("description") or d.get("feature")) for d in positive[:3])
        sentences.append(f"The strongest risk drivers were: {listed}.")
    elif drivers:
        sentences.append("No model driver pushed the score up materially.")
    if history:
        n_prior = history.get("n_prior", 0)
        avg = history.get("avg_amount")
        avg_txt = f", average amount {_fmt_amount(avg)}" if avg is not None else ""
        sentences.append(
            f"The customer has {n_prior} prior transactions"
            f"{avg_txt}, {history.get('last_30d_count', 0)} in the last 30 days."
        )
    if patterns:
        sentences.append("Suspected patterns: " + ", ".join(_humanise(p) for p in patterns) + ".")
    if evidence:
        refs = "; ".join(
            f"{e.get('title', e.get('source', ''))} ({e.get('section', '')})" for e in evidence[:3]
        )
        sentences.append(f"Relevant policy guidance: {refs}.")
    else:
        sentences.append("No policy evidence was retrieved (index empty or no match).")
    if action:
        sentences.append(
            f"The deterministic policy matrix recommends: {_humanise(action)}. "
            "This requires analyst approval before any action is taken."
        )
    summary = " ".join(sentences) or "Insufficient facts to describe this transaction."
    if len(summary) > SUMMARY_MAX_CHARS:
        summary = summary[: SUMMARY_MAX_CHARS - 3].rstrip() + "..."

    factors = [str(d.get("description") or d.get("feature")) for d in positive][:_MAX_FACTORS]
    cited = [str(e["id"]) for e in evidence if e.get("id")][:_MAX_CITED]
    return {"summary": summary, "risk_factors": factors, "cited_chunk_ids": cited}


def _as_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


class TemplateLLM:
    """Deterministic ``LLMProvider``: same facts -> same narrative. Always available."""

    name = "template"

    def is_available(self) -> bool:
        return True

    def generate_json(
        self,
        system: str,
        user: str,
        schema: dict[str, Any],
        *,
        temperature: float = 0.0,
    ) -> dict[str, Any]:
        return template_narrative(extract_facts(user))
