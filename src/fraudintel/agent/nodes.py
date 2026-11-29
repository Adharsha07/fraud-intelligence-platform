"""Graph node functions (ARCHITECTURE.md 6.3). Each node is ``(state, deps) -> partial state``.

Dependencies are injected through ``AgentDeps`` (bound in ``graph.build_graph``) so tests can use
fakes. Only JSON-serialisable values are written to the state (checkpoint portability).

Side effects: only ``score_and_explain`` (persists the score) and ``finalize`` (report file + audit
rows) write anything. ``human_review`` is side-effect free because LangGraph re-executes it from the
start when the workflow is resumed. ``finalize`` may be re-run after a failure (see
``InvestigationService.decide``), so it is idempotent.
"""

from __future__ import annotations

import logging
import statistics
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from langgraph.types import interrupt

from fraudintel.agent import prompts, rules
from fraudintel.agent.state import InvestigationState
from fraudintel.domain.investigation import (
    AuditEvent,
    Decision,
    Evidence,
    Investigation,
    InvestigationStatus,
    Recommendation,
    RecommendedAction,
    compute_final_action,
    utc_now,
)
from fraudintel.domain.scoring import ScoreResult
from fraudintel.domain.transaction import FraudPattern, Transaction
from fraudintel.llm.fallback import TemplateLLM
from fraudintel.reports.markdown import write_report

if TYPE_CHECKING:
    from fraudintel.config import Settings
    from fraudintel.llm.base import LLMProvider

__all__ = [
    "AgentDeps",
    "assess_risk",
    "fail",
    "finalize",
    "human_review",
    "investigation_from_state",
    "load_context",
    "recommend",
    "retrieve_evidence",
    "route_after_load",
    "score_and_explain",
    "summarize_history",
]

log = logging.getLogger(__name__)

_MAX_LISTED = 10
_ACTION_POLICY_K = 2
_PER_PATTERN_K = 2
_MAX_PATTERN_SEARCHES = 2


@dataclass
class AgentDeps:
    """Everything the nodes need. ``scorer`` follows the ``ml.scoring.FraudScorer`` interface
    (``score_transaction(txn, *, persist)``); ``retriever`` the ``PolicyRetriever`` interface."""

    settings: Settings
    scorer: Any
    retriever: Any
    llm: LLMProvider
    txn_repo: Any
    inv_repo: Any
    fallback_llm: LLMProvider = field(default_factory=TemplateLLM)


# --------------------------------------------------------------------------- helpers


def summarize_history(txn: Transaction, history: list[Transaction]) -> dict[str, Any]:
    """n_prior, last_30d_count, avg/median/std amount, countries, devices, last_txn_at."""
    amounts = [float(t.amount) for t in history]
    cutoff = txn.timestamp - timedelta(days=30)
    return {
        "n_prior": len(history),
        "last_30d_count": sum(1 for t in history if t.timestamp >= cutoff),
        "avg_amount": round(statistics.fmean(amounts), 2) if amounts else None,
        "median_amount": round(statistics.median(amounts), 2) if amounts else None,
        "std_amount": round(statistics.pstdev(amounts), 2) if len(amounts) > 1 else None,
        "countries": sorted({t.country for t in history})[:_MAX_LISTED],
        "devices": sorted({t.device_id for t in history})[:_MAX_LISTED],
        "last_txn_at": history[-1].timestamp.isoformat() if history else None,
    }


def _evidence(state: InvestigationState) -> list[Evidence]:
    return [Evidence.model_validate(e) for e in state.get("evidence") or []]


def investigation_from_state(
    base: Investigation, state: InvestigationState, status: InvestigationStatus, *, error: str | None = None
) -> Investigation:
    """Merge workflow state into the read-model snapshot (validated)."""
    data = base.model_dump()
    if state.get("score"):
        data["score"] = ScoreResult.model_validate(state["score"])
    if state.get("history_summary") is not None:
        data["history_summary"] = state["history_summary"]
    if "evidence" in state:
        data["evidence"] = _evidence(state)
    if state.get("narrative"):
        data["narrative"] = state["narrative"]
        data["narrative_source"] = state.get("narrative_source")
    if state.get("recommendation"):
        data["recommendation"] = Recommendation.model_validate(state["recommendation"])
    if state.get("decision"):
        data["decision"] = Decision.model_validate(state["decision"])
    if state.get("final_action"):
        data["final_action"] = state["final_action"]
    if state.get("report_path"):
        data["report_path"] = state["report_path"]
    data["status"] = status
    data["error"] = error
    data["updated_at"] = utc_now()
    return Investigation.model_validate(data)


# --------------------------------------------------------------------------- nodes


def load_context(state: InvestigationState, deps: AgentDeps) -> dict[str, Any]:
    txn = deps.txn_repo.get(state["transaction_id"])
    if txn is None:
        return {"error": f"transaction {state['transaction_id']} not found"}
    history = deps.txn_repo.history(txn.customer_id, before=txn.timestamp)
    return {"transaction": txn.without_labels(), "history_summary": summarize_history(txn, history)}


def route_after_load(state: InvestigationState) -> str:
    return "fail" if state.get("error") else "continue"


def fail(state: InvestigationState, deps: AgentDeps) -> dict[str, Any]:
    log.warning("investigation failed in workflow", extra={"investigation_id": state.get("investigation_id")})
    return {"error": state.get("error") or "investigation failed"}


def score_and_explain(state: InvestigationState, deps: AgentDeps) -> dict[str, Any]:
    txn = Transaction.model_validate(state["transaction"])
    score: ScoreResult = deps.scorer.score_transaction(txn, persist=True)
    return {
        "score": score.model_dump(mode="json"),
        "suspected_patterns": [p.value for p in rules.pattern_hints(score)],
    }


def _recommended_action(state: InvestigationState, deps: AgentDeps) -> RecommendedAction:
    """The deterministic action stored by ``retrieve_evidence``; recomputed for older checkpoints
    that lack the key (same pure function, so the result is identical)."""
    stored = state.get("recommended_action")
    if stored:
        try:
            return RecommendedAction(stored)
        except ValueError:
            log.warning("ignoring unknown recommended_action in state", extra={"value": str(stored)[:64]})
    return rules.choose_action(
        ScoreResult.model_validate(state["score"]),
        state.get("suspected_patterns") or [],
        state["transaction"],
        sar_amount_threshold=deps.settings.sar_amount_threshold,
    )


def _search(deps: AgentDeps, query: str, k: int) -> list[Evidence]:
    try:
        return list(deps.retriever.search(query, k=k))
    except Exception as exc:  # retrieval must never fail the investigation (6.5)
        log.warning("policy retrieval failed", extra={"reason": type(exc).__name__})
        return []


def retrieve_evidence(state: InvestigationState, deps: AgentDeps) -> dict[str, Any]:
    """Per-pattern searches (strongest first), a search for the policy governing the
    deterministic action, then a driver query;
    de-duplicated by chunk_id and capped at ``settings.rag_max_evidence``.

    The deterministic action is computed here once (``rules.choose_action``) and stored as
    ``recommended_action`` for ``assess_risk`` / ``recommend``."""
    score = ScoreResult.model_validate(state["score"])
    patterns = [FraudPattern(p) for p in state.get("suspected_patterns") or []]
    drivers = [c.description for c in score.top_contributions if c.contribution > 0][:3]

    # The deterministic action is known already; fetch the policy that governs it.
    action = rules.choose_action(
        score, patterns, state["transaction"], sar_amount_threshold=deps.settings.sar_amount_threshold
    )

    hits: list[Evidence] = []
    for pattern in patterns[:_MAX_PATTERN_SEARCHES]:
        hits += _search(deps, rules.PATTERN_QUERIES[pattern], _PER_PATTERN_K)
    hits += _search(deps, rules.ACTION_QUERIES[action], _ACTION_POLICY_K)
    general = " ".join([*(p.value.replace("_", " ") for p in patterns), *drivers]) or "fraud risk review"
    hits += _search(deps, general, deps.settings.rag_top_k)

    unique: dict[str, Evidence] = {}
    for ev in hits:
        unique.setdefault(ev.chunk_id, ev)
    evidence = list(unique.values())[: deps.settings.rag_max_evidence]
    return {"evidence": [e.model_dump(mode="json") for e in evidence], "recommended_action": action.value}


def _llm_available(llm: LLMProvider) -> bool:
    try:
        return bool(llm.is_available())
    except Exception:
        return False


def assess_risk(state: InvestigationState, deps: AgentDeps) -> dict[str, Any]:
    """LLM narrative (validated, bounded retries) with a deterministic template fallback (AC9)."""
    evidence = _evidence(state)
    patterns = state.get("suspected_patterns") or []
    facts = prompts.build_facts(
        transaction=state["transaction"],
        score=state["score"],
        history=state.get("history_summary"),
        patterns=patterns,
        evidence=evidence,
        recommended_action=_recommended_action(state, deps).value,
    )
    user = prompts.build_user_prompt(facts, evidence)
    allowed = [e.chunk_id for e in evidence]

    llm = deps.llm
    use_llm = not isinstance(llm, TemplateLLM) and _llm_available(llm)
    if use_llm:
        attempts = 1 + max(0, int(deps.settings.llm_max_retries))
        for attempt in range(1, attempts + 1):
            started = time.perf_counter()
            try:
                raw = llm.generate_json(
                    prompts.SYSTEM_PROMPT,
                    user,
                    prompts.NARRATIVE_SCHEMA,
                    temperature=deps.settings.llm_temperature,
                )
                out = prompts.validate_narrative(raw, allowed)
                log.info(
                    "narrative generated",
                    extra={
                        "model": llm.name,
                        "attempt": attempt,
                        "latency_ms": round((time.perf_counter() - started) * 1000),
                        "summary_chars": len(out.summary),
                    },
                )
                return {
                    "narrative": out.summary,
                    "narrative_source": "llm",
                    "narrative_cited_ids": out.cited_chunk_ids,
                }
            except Exception as exc:  # LLM errors never propagate past the node (7.3)
                log.warning(
                    "narrative attempt failed",
                    extra={
                        "model": getattr(llm, "name", "?"),
                        "attempt": attempt,
                        "reason": type(exc).__name__,
                    },
                )
        log.warning("LLM narrative failed after retries; using template fallback")

    out = prompts.validate_narrative(
        deps.fallback_llm.generate_json(prompts.SYSTEM_PROMPT, user, {}), allowed
    )
    return {
        "narrative": out.summary,
        "narrative_source": "template",
        "narrative_cited_ids": out.cited_chunk_ids,
    }


def recommend(state: InvestigationState, deps: AgentDeps) -> dict[str, Any]:
    """Full deterministic recommendation (rationale + citations need the evidence). The action
    is the same pure function as the stored ``recommended_action``; a mismatch is only logged."""
    score = ScoreResult.model_validate(state["score"])
    rec = rules.recommend(
        score,
        state.get("suspected_patterns") or [],
        state["transaction"],
        _evidence(state),
        sar_amount_threshold=deps.settings.sar_amount_threshold,
    )
    stored = state.get("recommended_action")
    if stored and stored != rec.action.value:
        log.warning(
            "recommended action differs from the value computed during retrieval",
            extra={"investigation_id": state.get("investigation_id"), "stored": str(stored)[:64]},
        )
    return {"recommendation": rec.model_dump(mode="json"), "recommended_action": rec.action.value}


def human_review(state: InvestigationState, deps: AgentDeps) -> dict[str, Any]:
    """Pause for the analyst. Re-executed on resume, so it must stay side-effect free."""
    decision = interrupt(
        {
            "investigation_id": state["investigation_id"],
            "recommendation": state["recommendation"],
            "evidence_ids": [e["chunk_id"] for e in state.get("evidence") or []],
        }
    )
    return {"decision": decision}


def _audited_events(deps: AgentDeps, inv_id: str) -> set[str]:
    return {entry.event for entry in deps.inv_repo.audit(inv_id)}


def finalize(state: InvestigationState, deps: AgentDeps) -> dict[str, Any]:
    """Validate the decision, compute the final action, write the report, then the audit rows.

    Order (fix R1): the report is written first and each audit row is appended only after its step
    succeeded, so a failure never leaves a ``decision_recorded`` row for a decision that was not
    finalised. The node is re-run when a failed finalisation is retried, so it is idempotent: the
    report write is an atomic overwrite and an audit event already recorded for this investigation
    is not appended again (exactly one ``decision_recorded`` / ``report_generated``)."""
    decision = Decision.model_validate(state["decision"])
    recommendation = Recommendation.model_validate(state["recommendation"])
    final_action = compute_final_action(decision, recommendation)
    inv_id, txn_id = state["investigation_id"], state["transaction_id"]

    base = deps.inv_repo.get(inv_id) or Investigation(
        investigation_id=inv_id, transaction_id=txn_id, status=InvestigationStatus.RUNNING
    )
    merged: InvestigationState = {**state, "final_action": final_action.value}  # type: ignore[typeddict-item]
    inv = investigation_from_state(base, merged, InvestigationStatus.COMPLETED)
    txn = Transaction.model_validate(state["transaction"])
    path = write_report(inv, txn, deps.settings.reports_dir)

    recorded = _audited_events(deps, inv_id)
    if AuditEvent.DECISION_RECORDED.value not in recorded:
        deps.inv_repo.append_audit(
            inv_id,
            txn_id,
            AuditEvent.DECISION_RECORDED.value,
            decision.analyst,
            {
                "decision": decision.decision.value,
                "recommended_action": recommendation.action.value,
                "final_action": final_action.value,
                "notes": decision.notes,
            },
        )
    if AuditEvent.REPORT_GENERATED.value not in recorded:
        deps.inv_repo.append_audit(
            inv_id, txn_id, AuditEvent.REPORT_GENERATED.value, "system", {"report_file": path.name}
        )
    return {"final_action": final_action.value, "report_path": str(path)}
