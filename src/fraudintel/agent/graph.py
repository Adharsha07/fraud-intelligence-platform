"""LangGraph workflow (ARCHITECTURE.md 6.1, ADR-007).

START -> load_context -(error)-> fail -> END
                      \\-> score_and_explain -> retrieve_evidence -> assess_risk -> recommend
                          -> human_review (interrupt) -> finalize -> END

``thread_id`` = investigation_id. Use ``SqliteSaver`` (separate checkpoints DB) in the app and
``InMemorySaver`` in tests.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from fraudintel.agent import nodes
from fraudintel.agent.nodes import AgentDeps
from fraudintel.agent.state import InvestigationState

__all__ = ["HUMAN_REVIEW_NODE", "NODE_NAMES", "build_graph", "thread_config"]

HUMAN_REVIEW_NODE = "human_review"
NODE_NAMES = (
    "load_context",
    "fail",
    "score_and_explain",
    "retrieve_evidence",
    "assess_risk",
    "recommend",
    HUMAN_REVIEW_NODE,
    "finalize",
)


def _bind(
    fn: Callable[[InvestigationState, AgentDeps], dict[str, Any]], deps: AgentDeps
) -> Callable[..., Any]:
    def node(state: InvestigationState) -> dict[str, Any]:
        return fn(state, deps)

    node.__name__ = fn.__name__
    return node


def thread_config(investigation_id: str) -> dict[str, Any]:
    return {"configurable": {"thread_id": investigation_id}}


def build_graph(deps: AgentDeps, checkpointer: BaseCheckpointSaver | None = None) -> Any:
    """Compile the investigation graph with dependencies bound to each node."""
    g: StateGraph = StateGraph(InvestigationState)
    for name in NODE_NAMES:
        g.add_node(name, _bind(getattr(nodes, name), deps))
    g.add_edge(START, "load_context")
    g.add_conditional_edges(
        "load_context", nodes.route_after_load, {"fail": "fail", "continue": "score_and_explain"}
    )
    g.add_edge("fail", END)
    g.add_edge("score_and_explain", "retrieve_evidence")
    g.add_edge("retrieve_evidence", "assess_risk")
    g.add_edge("assess_risk", "recommend")
    g.add_edge("recommend", HUMAN_REVIEW_NODE)
    g.add_edge(HUMAN_REVIEW_NODE, "finalize")
    g.add_edge("finalize", END)
    return g.compile(checkpointer=checkpointer)
