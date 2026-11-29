"""Fix cycle 1: decision durability on finalize failure (R1), crash after resume (R4), lock map
cleanup (R8) and the single deterministic-action computation (R11). Offline; fakes only."""

from __future__ import annotations

import gc
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver

from fraudintel.agent import nodes, rules
from fraudintel.agent.graph import thread_config
from fraudintel.agent.service import FinalizationError, InvestigationService
from fraudintel.domain.investigation import (
    DecisionType,
    Investigation,
    InvestigationStatus,
    RecommendedAction,
)
from fraudintel.domain.transaction import Transaction
from fraudintel.errors import ConflictError
from fraudintel.reports import markdown

MakeService = Callable[..., InvestigationService]

OVERRIDE = {
    "decision": "override",
    "analyst": "alice.analyst",
    "notes": "Block only",
    "final_action": "block_card_and_contact_customer",
}


def _events(inv_repo: Any, inv_id: str) -> list[str]:
    return [a.event for a in inv_repo.audit(inv_id)]


def _fail_report_writes(monkeypatch: pytest.MonkeyPatch, times: int = 1) -> list[int]:
    """Make ``finalize``'s report write raise ``OSError`` ``times`` times, then delegate."""
    calls: list[int] = []
    real = markdown.write_report

    def flaky(inv: Investigation, txn: Transaction, out_dir: Path) -> Path:
        calls.append(1)
        if len(calls) <= times:
            raise OSError("disk full")
        return real(inv, txn, out_dir)

    monkeypatch.setattr(nodes, "write_report", flaky)
    return calls


def _decide(svc: InvestigationService, inv_id: str, **body: Any) -> Investigation:
    payload = {**OVERRIDE, **body}
    return svc.decide(
        inv_id,
        payload["decision"],
        payload["analyst"],
        notes=payload["notes"],
        final_action=payload["final_action"],
    )


# ----------------------------------------------------------------------------- R1


def test_report_write_failure_keeps_decision_retryable_then_retry_completes(
    make_service: MakeService,
    ato_txn: Transaction,
    inv_repo: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = make_service()
    inv = svc.start(ato_txn.transaction_id)
    inv_id = inv.investigation_id
    calls = _fail_report_writes(monkeypatch, times=1)

    with pytest.raises(FinalizationError) as err:
        _decide(svc, inv_id)
    assert err.value.http_status == 503 and err.value.code == "finalize_failed"
    assert err.value.context == {"investigation_id": inv_id}
    assert "resubmit the same decision" in err.value.message

    pending = inv_repo.get(inv_id)
    assert pending.status is InvestigationStatus.AWAITING_APPROVAL  # retryable, not FAILED
    assert pending.decision is not None
    assert pending.decision.decision is DecisionType.OVERRIDE
    assert pending.decision.analyst == "alice.analyst"
    assert pending.decision.notes == "Block only"
    assert pending.decision.final_action is RecommendedAction.BLOCK_AND_CONTACT
    assert pending.final_action is None and pending.report_path is None
    assert pending.error and "finalization failed: OSError" in pending.error
    assert inv_repo.active_for_txn(ato_txn.transaction_id).investigation_id == inv_id
    # no audit row for a step that did not succeed
    assert _events(inv_repo, inv_id) == ["investigation_started", "awaiting_approval"]
    assert svc.graph.get_state(thread_config(inv_id)).next == ("finalize",)
    assert list(Path(svc.settings.reports_dir).glob("*.md")) == []

    done = _decide(svc, inv_id)  # same decision, same call path -> retry finalize

    assert len(calls) == 2
    assert done.status is InvestigationStatus.COMPLETED
    assert done.final_action is RecommendedAction.BLOCK_AND_CONTACT
    assert done.error is None
    assert done.decision is not None
    assert done.decision.decided_at == pending.decision.decided_at  # the original decision was used
    assert inv_repo.get(inv_id) == done
    report = Path(done.report_path).read_text(encoding="utf-8")
    assert "**OVERRIDE**" in report and "**block_card_and_contact_customer**" in report
    assert _events(inv_repo, inv_id) == [
        "investigation_started",
        "awaiting_approval",
        "decision_recorded",
        "report_generated",
    ]
    recorded = [a for a in inv_repo.audit(inv_id) if a.event == "decision_recorded"]
    assert recorded[0].actor == "alice.analyst"
    assert recorded[0].details["final_action"] == RecommendedAction.BLOCK_AND_CONTACT.value
    with pytest.raises(ConflictError):  # completed: no further decisions
        _decide(svc, inv_id)


@pytest.mark.parametrize(
    "change",
    [
        {"decision": "approve", "notes": "", "final_action": None},
        {"final_action": "escalate_to_compliance"},
        {"analyst": "mallory"},
        {"notes": "Something else"},
    ],
)
def test_retry_with_a_different_decision_conflicts_and_keeps_the_original(
    make_service: MakeService,
    ato_txn: Transaction,
    inv_repo: Any,
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, Any],
) -> None:
    svc = make_service()
    inv_id = svc.start(ato_txn.transaction_id).investigation_id
    _fail_report_writes(monkeypatch, times=1)
    with pytest.raises(FinalizationError):
        _decide(svc, inv_id)
    before = inv_repo.get(inv_id)

    with pytest.raises(ConflictError) as err:
        _decide(svc, inv_id, **change)
    assert "resubmit the same decision" in err.value.message
    assert inv_repo.get(inv_id) == before  # nothing changed
    assert svc.graph.get_state(thread_config(inv_id)).next == ("finalize",)
    assert "decision_recorded" not in _events(inv_repo, inv_id)

    done = _decide(svc, inv_id, notes="  Block only ")  # outer whitespace is not a different decision
    assert done.status is InvestigationStatus.COMPLETED
    assert done.decision.analyst == "alice.analyst"
    assert done.final_action is RecommendedAction.BLOCK_AND_CONTACT


def test_audit_failure_after_decision_row_retry_records_exactly_one_of_each(
    make_service: MakeService,
    ato_txn: Transaction,
    inv_repo: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``finalize`` is idempotent: a retry never duplicates an audit row that was already written."""
    svc = make_service()
    inv_id = svc.start(ato_txn.transaction_id).investigation_id
    real_append = inv_repo.append_audit
    failed: list[str] = []

    def flaky_append(inv: str, txn: str, event: str, actor: str, details: Any = None) -> int:
        if event == "report_generated" and not failed:
            failed.append(event)
            raise RuntimeError("database is locked")
        return real_append(inv, txn, event, actor, details)

    monkeypatch.setattr(inv_repo, "append_audit", flaky_append)
    with pytest.raises(FinalizationError):
        svc.decide(inv_id, "approve", "bob")
    assert inv_repo.get(inv_id).status is InvestigationStatus.AWAITING_APPROVAL
    assert _events(inv_repo, inv_id).count("decision_recorded") == 1

    done = svc.decide(inv_id, "approve", "bob")
    assert done.status is InvestigationStatus.COMPLETED
    events = _events(inv_repo, inv_id)
    assert events.count("decision_recorded") == 1 and events.count("report_generated") == 1
    assert Path(done.report_path).is_file()


def test_failed_finalize_is_retried_by_a_new_service_after_restart(
    make_service: MakeService,
    ato_txn: Transaction,
    inv_repo: Any,
    tmp_settings: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = str(tmp_settings.checkpoint_db_path)
    conn1 = sqlite3.connect(path, check_same_thread=False)
    try:
        svc1 = make_service(checkpointer=SqliteSaver(conn1))
        inv_id = svc1.start(ato_txn.transaction_id).investigation_id
        _fail_report_writes(monkeypatch, times=1)
        with pytest.raises(FinalizationError):
            svc1.decide(inv_id, "approve", "carol")
    finally:
        conn1.close()

    conn2 = sqlite3.connect(path, check_same_thread=False)
    try:
        done = make_service(checkpointer=SqliteSaver(conn2)).decide(inv_id, "approve", "carol")
    finally:
        conn2.close()
    assert done.status is InvestigationStatus.COMPLETED
    assert done.final_action is RecommendedAction.ESCALATE_COMPLIANCE
    assert _events(inv_repo, inv_id).count("decision_recorded") == 1


def test_failure_before_the_resume_is_checkpointed_keeps_decision(
    make_service: MakeService,
    ato_txn: Transaction,
    inv_repo: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The graph call itself fails (checkpoint still at human_review): the decision is kept on the
    investigation and a retry must use it, not a different one."""
    svc = make_service()
    inv_id = svc.start(ato_txn.transaction_id).investigation_id
    real_invoke = svc.graph.invoke
    attempts: list[int] = []

    def broken_once(*args: Any, **kwargs: Any) -> Any:
        attempts.append(1)
        if len(attempts) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real_invoke(*args, **kwargs)

    monkeypatch.setattr(svc.graph, "invoke", broken_once)
    with pytest.raises(FinalizationError):
        svc.decide(inv_id, "reject", "dana", notes="Customer confirmed travel")
    pending = inv_repo.get(inv_id)
    assert pending.status is InvestigationStatus.AWAITING_APPROVAL
    assert pending.decision is not None and pending.decision.decision is DecisionType.REJECT
    assert svc.graph.get_state(thread_config(inv_id)).next == ("human_review",)

    with pytest.raises(ConflictError):
        svc.decide(inv_id, "approve", "dana")
    done = svc.decide(inv_id, "reject", "dana", notes="Customer confirmed travel")
    assert done.status is InvestigationStatus.COMPLETED
    assert done.final_action is RecommendedAction.CLEAR
    assert done.decision.decided_at == pending.decision.decided_at


# ----------------------------------------------------------------------------- R4


def test_crash_after_resume_before_save_recovers_completed_and_conflicts(
    make_service: MakeService,
    ato_txn: Transaction,
    inv_repo: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saver = InMemorySaver()
    svc = make_service(checkpointer=saver)
    inv_id = svc.start(ato_txn.transaction_id).investigation_id
    real_save = inv_repo.save

    def crash_on_completed(inv: Investigation) -> None:
        if inv.status is InvestigationStatus.COMPLETED:
            raise SystemExit("process killed")  # simulated crash: not an Exception subclass
        real_save(inv)

    monkeypatch.setattr(inv_repo, "save", crash_on_completed)
    with pytest.raises(SystemExit):
        svc.decide(inv_id, "approve", "erin")
    monkeypatch.setattr(inv_repo, "save", real_save)
    assert inv_repo.get(inv_id).status is InvestigationStatus.AWAITING_APPROVAL  # read model is stale
    snapshot = svc.graph.get_state(thread_config(inv_id))
    assert snapshot.next == () and snapshot.values["final_action"] and snapshot.values["report_path"]

    restarted = make_service(checkpointer=saver)  # new process, same checkpoint store
    with pytest.raises(ConflictError) as err:
        restarted.decide(inv_id, "reject", "frank", notes="too late now")
    assert "already decided" in err.value.message

    recovered = inv_repo.get(inv_id)
    assert recovered.status is InvestigationStatus.COMPLETED  # not FAILED
    assert recovered.decision.analyst == "erin"
    assert recovered.final_action is RecommendedAction.ESCALATE_COMPLIANCE
    assert recovered.report_path and Path(recovered.report_path).is_file()
    events = _events(inv_repo, inv_id)
    assert events.count("decision_recorded") == 1 and "investigation_failed" not in events
    with pytest.raises(ConflictError):
        restarted.decide(inv_id, "approve", "erin")


# ----------------------------------------------------------------------------- R8


def test_lock_entries_are_dropped_when_no_longer_held(
    make_service: MakeService, ato_txn: Transaction
) -> None:
    svc = make_service()
    inv = svc.start(ato_txn.transaction_id)
    svc.decide(inv.investigation_id, "approve", "alice")
    gc.collect()
    assert len(svc._locks) == 0  # terminal investigation: no entry left behind

    held = svc._lock_for("INV-0000000000aa")
    assert svc._lock_for("INV-0000000000aa") is held  # same lock while referenced
    assert "INV-0000000000aa" in svc._locks
    del held
    gc.collect()
    assert "INV-0000000000aa" not in svc._locks


def test_held_lock_still_serialises_decide(make_service: MakeService, ato_txn: Transaction) -> None:
    svc = make_service()
    inv_id = svc.start(ato_txn.transaction_id).investigation_id
    results: list[Any] = []
    with svc._lock_for(inv_id):
        worker = threading.Thread(target=lambda: results.append(svc.decide(inv_id, "approve", "alice")))
        worker.start()
        worker.join(timeout=0.3)
        assert worker.is_alive() and results == []  # blocked on the same lock
    worker.join(timeout=10)
    assert results and results[0].status is InvestigationStatus.COMPLETED


# ----------------------------------------------------------------------------- R11


def test_deterministic_action_computed_once_and_stored(
    make_service: MakeService,
    ato_txn: Transaction,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_recommend = rules.recommend
    calls: list[int] = []

    def counting(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return real_recommend(*args, **kwargs)

    monkeypatch.setattr(rules, "recommend", counting)
    svc = make_service()
    inv = svc.start(ato_txn.transaction_id)
    assert len(calls) == 1  # only the recommend node builds the full recommendation
    values = svc.graph.get_state(thread_config(inv.investigation_id)).values
    assert values["recommended_action"] == RecommendedAction.ESCALATE_COMPLIANCE.value
    assert inv.recommendation.action is RecommendedAction.ESCALATE_COMPLIANCE


def test_assess_risk_recomputes_action_for_old_checkpoints(
    make_service: MakeService, ato_txn: Transaction
) -> None:
    """A checkpoint written before ``recommended_action`` existed still yields the same facts."""
    svc = make_service()
    inv = svc.start(ato_txn.transaction_id)
    values = dict(svc.graph.get_state(thread_config(inv.investigation_id)).values)
    captured: list[str] = []

    class Capture:
        name = "capture"

        def is_available(self) -> bool:
            return True

        def generate_json(self, system: str, user: str, schema: dict, *, temperature: float = 0.0) -> dict:
            captured.append(user)
            return {"summary": "ok", "risk_factors": [], "cited_chunk_ids": []}

    deps = nodes.AgentDeps(**{**svc.deps.__dict__, "llm": Capture()})
    old = {k: v for k, v in values.items() if k != "recommended_action"}
    nodes.assess_risk(old, deps)  # type: ignore[arg-type]
    nodes.assess_risk({**old, "recommended_action": "not-an-action"}, deps)  # type: ignore[typeddict-item]
    assert len(captured) == 2
    for user in captured:
        assert '"recommended_action": "escalate_to_compliance"' in user
    out = nodes.recommend(old, deps)  # type: ignore[arg-type]
    assert out["recommended_action"] == out["recommendation"]["action"] == "escalate_to_compliance"
