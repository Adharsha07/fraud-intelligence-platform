from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from fraudintel.domain.investigation import (
    AuditEvent,
    Decision,
    DecisionType,
    Evidence,
    Investigation,
    InvestigationStatus,
    Recommendation,
    RecommendedAction,
    new_investigation_id,
)
from fraudintel.domain.transaction import FraudPattern
from fraudintel.errors import ConflictError, NotFoundError
from fraudintel.storage.db import Database, connect
from fraudintel.storage.investigations_repo import InvestigationsRepo


def _running(txn_id: str, created: datetime | None = None) -> Investigation:
    created = created or datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
    return Investigation(
        investigation_id=new_investigation_id(),
        transaction_id=txn_id,
        status=InvestigationStatus.RUNNING,
        created_at=created,
        updated_at=created,
    )


def _awaiting(inv: Investigation, score) -> Investigation:
    evidence = Evidence(
        chunk_id="account_takeover_policy#detection-indicators-0",
        source="account_takeover_policy.md",
        title="Account Takeover Policy",
        section="Detection indicators",
        text="New device plus foreign country is a strong ATO indicator.",
        score=0.82,
        retrieval_mode="vector",
    )
    rec = Recommendation(
        action=RecommendedAction.BLOCK_AND_CONTACT,
        rationale="High risk with ATO indicators",
        suspected_patterns=[FraudPattern.ACCOUNT_TAKEOVER],
        cited_chunk_ids=[evidence.chunk_id],
    )
    return inv.model_copy(
        update={
            "status": InvestigationStatus.AWAITING_APPROVAL,
            "score": score,
            "history_summary": {"n_prior": 4, "countries": ["US"]},
            "evidence": [evidence],
            "narrative": "Summary",
            "narrative_source": "template",
            "recommendation": rec,
            "updated_at": inv.updated_at + timedelta(seconds=5),
        }
    )


def test_full_lifecycle_round_trip(
    ingested_transactions, inv_repo: InvestigationsRepo, make_score_result
) -> None:
    txn_id = ingested_transactions[0].transaction_id
    inv = _running(txn_id)
    inv_repo.save(inv)
    assert inv_repo.get(inv.investigation_id) == inv
    assert inv_repo.active_for_txn(txn_id) == inv

    awaiting = _awaiting(inv, make_score_result(txn_id, 0.91))
    inv_repo.save(awaiting)
    loaded = inv_repo.get(inv.investigation_id)
    assert loaded == awaiting
    assert loaded is not None and loaded.evidence[0].retrieval_mode == "vector"

    decision = Decision(decision=DecisionType.APPROVE, analyst="alice", notes="confirmed")
    completed = Investigation.model_validate(
        {
            **awaiting.model_dump(),
            "status": InvestigationStatus.COMPLETED,
            "decision": decision,
            "final_action": RecommendedAction.BLOCK_AND_CONTACT,
            "report_path": f"reports/generated/{inv.investigation_id}.md",
            "updated_at": awaiting.updated_at + timedelta(seconds=5),
        }
    )
    inv_repo.save(completed)
    assert inv_repo.get(inv.investigation_id) == completed
    assert inv_repo.active_for_txn(txn_id) is None
    assert inv_repo.count() == 1
    assert inv_repo.count(InvestigationStatus.COMPLETED) == 1


def test_save_does_not_change_immutable_columns(
    db, ingested_transactions, inv_repo: InvestigationsRepo
) -> None:
    inv = _running(ingested_transactions[0].transaction_id)
    inv_repo.save(inv)
    later = inv.model_copy(
        update={
            "status": InvestigationStatus.FAILED,
            "error": "x",
            "updated_at": inv.updated_at + timedelta(minutes=1),
        }
    )
    inv_repo.save(later)
    with db.session() as conn:
        row = conn.execute("SELECT status, created_at, updated_at FROM investigations").fetchone()
    assert row[0] == "failed"
    assert row[1] < row[2]


def test_list_filters_and_orders(ingested_transactions, inv_repo: InvestigationsRepo) -> None:
    base = datetime(2026, 3, 1, tzinfo=UTC)
    invs = [
        _running(t.transaction_id, base + timedelta(minutes=i))
        for i, t in enumerate(ingested_transactions[:3])
    ]
    for inv in invs:
        inv_repo.save(inv)
    failed = invs[0].model_copy(
        update={
            "status": InvestigationStatus.FAILED,
            "error": "boom",
            "updated_at": base + timedelta(hours=1),
        }
    )
    inv_repo.save(failed)
    assert [i.investigation_id for i in inv_repo.list()] == [
        invs[0].investigation_id,
        invs[2].investigation_id,
        invs[1].investigation_id,
    ]
    assert [i.investigation_id for i in inv_repo.list(status="running")] == [
        invs[2].investigation_id,
        invs[1].investigation_id,
    ]
    assert len(inv_repo.list(limit=1, offset=1)) == 1
    assert inv_repo.count("running") == 2
    assert inv_repo.for_txn(ingested_transactions[0].transaction_id) == [failed]


def test_mark_stale_running_failed(ingested_transactions, inv_repo: InvestigationsRepo) -> None:
    running = _running(ingested_transactions[0].transaction_id)
    inv_repo.save(running)
    updated = inv_repo.mark_stale_running_failed()
    assert [u.investigation_id for u in updated] == [running.investigation_id]
    reloaded = inv_repo.get(running.investigation_id)
    assert reloaded is not None
    assert reloaded.status is InvestigationStatus.FAILED
    assert reloaded.error == "interrupted by restart"
    assert inv_repo.mark_stale_running_failed() == []


def test_save_unknown_transaction_raises_not_found(db, inv_repo: InvestigationsRepo) -> None:
    with pytest.raises(NotFoundError):
        inv_repo.save(_running("TXN-87654321"))


# ----------------------------------------------------------------------------- one active per txn (R7)


def _failed(inv: Investigation) -> Investigation:
    return inv.model_copy(
        update={
            "status": InvestigationStatus.FAILED,
            "error": "boom",
            "updated_at": inv.updated_at + timedelta(seconds=1),
        }
    )


def _completed(awaiting: Investigation) -> Investigation:
    return Investigation.model_validate(
        {
            **awaiting.model_dump(),
            "status": InvestigationStatus.COMPLETED,
            "decision": Decision(decision=DecisionType.APPROVE, analyst="alice"),
            "final_action": RecommendedAction.BLOCK_AND_CONTACT,
            "updated_at": awaiting.updated_at + timedelta(seconds=1),
        }
    )


@pytest.mark.parametrize("second_status", ["running", "awaiting_approval"])
def test_second_active_investigation_for_txn_conflicts(
    ingested_transactions, inv_repo: InvestigationsRepo, make_score_result, second_status: str
) -> None:
    txn_id = ingested_transactions[0].transaction_id
    first = _running(txn_id)
    inv_repo.save(first)
    second = _running(txn_id, datetime(2026, 3, 1, 13, 0, tzinfo=UTC))
    if second_status == "awaiting_approval":
        second = _awaiting(second, make_score_result(txn_id, 0.9))
    with pytest.raises(ConflictError) as info:
        inv_repo.save(second)
    assert not isinstance(info.value, sqlite3.Error)
    assert info.value.code == "conflict" and info.value.http_status == 409
    assert info.value.context == {"transaction_id": txn_id, "investigation_id": first.investigation_id}
    assert first.investigation_id in info.value.message
    assert inv_repo.get(second.investigation_id) is None  # nothing written
    assert inv_repo.for_txn(txn_id) == [first]
    # other transactions are unaffected
    inv_repo.save(_running(ingested_transactions[1].transaction_id))


def test_active_awaiting_then_new_running_conflicts(
    ingested_transactions, inv_repo: InvestigationsRepo, make_score_result
) -> None:
    txn_id = ingested_transactions[0].transaction_id
    awaiting = _awaiting(_running(txn_id), make_score_result(txn_id, 0.9))
    inv_repo.save(awaiting)
    with pytest.raises(ConflictError) as info:
        inv_repo.save(_running(txn_id))
    assert info.value.context["investigation_id"] == awaiting.investigation_id


def test_reactivating_a_finished_investigation_conflicts(
    ingested_transactions, inv_repo: InvestigationsRepo
) -> None:
    """The UPDATE branch of the upsert is covered by the index too."""
    txn_id = ingested_transactions[0].transaction_id
    old = _running(txn_id)
    inv_repo.save(_failed(old))
    current = _running(txn_id)
    inv_repo.save(current)
    with pytest.raises(ConflictError) as info:
        inv_repo.save(old)  # failed -> running again while `current` is active
    assert info.value.context["investigation_id"] == current.investigation_id
    reloaded = inv_repo.get(old.investigation_id)
    assert reloaded is not None and reloaded.status is InvestigationStatus.FAILED


def test_finished_investigations_do_not_block_a_new_active_one(
    ingested_transactions, inv_repo: InvestigationsRepo, make_score_result
) -> None:
    txn_id = ingested_transactions[0].transaction_id
    base = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
    first = _running(txn_id, base)
    inv_repo.save(first)
    inv_repo.save(_failed(first))  # active -> failed releases the slot
    completed = _completed(
        _awaiting(_running(txn_id, base + timedelta(minutes=1)), make_score_result(txn_id))
    )
    inv_repo.save(completed)
    another_failed = _failed(_running(txn_id, base + timedelta(minutes=2)))
    inv_repo.save(another_failed)  # several finished rows per transaction are fine
    active = _running(txn_id, base + timedelta(minutes=3))
    inv_repo.save(active)
    active_awaiting = _awaiting(active, make_score_result(txn_id))
    inv_repo.save(active_awaiting)  # running -> awaiting_approval on the same row is fine
    assert inv_repo.active_for_txn(txn_id) == active_awaiting
    assert inv_repo.count() == 4
    assert inv_repo.count(InvestigationStatus.FAILED) == 2


def test_uniqueness_holds_across_independent_connections(db: Database, ingested_transactions) -> None:
    """Two repos with their own connections (as the CLI and API processes have) cannot both win."""
    txn_id = ingested_transactions[0].transaction_id
    conn_a, conn_b = connect(db.path), connect(db.path)
    try:
        repo_a, repo_b = InvestigationsRepo(conn_a), InvestigationsRepo(conn_b)
        assert repo_a.active_for_txn(txn_id) is None and repo_b.active_for_txn(txn_id) is None
        winner = _running(txn_id)
        repo_a.save(winner)
        with pytest.raises(ConflictError) as info:
            repo_b.save(_running(txn_id))
        assert info.value.context["investigation_id"] == winner.investigation_id
        # the caller-owned connection is still usable after the conflict
        assert repo_b.active_for_txn(txn_id) == winner
        assert not conn_b.in_transaction
    finally:
        conn_a.close()
        conn_b.close()
    assert InvestigationsRepo(Database(db.path)).count() == 1


def test_unknown_transaction_is_still_not_found_not_conflict(db, inv_repo: InvestigationsRepo) -> None:
    with pytest.raises(NotFoundError) as info:
        inv_repo.save(_running("TXN-87654321"))
    assert not isinstance(info.value, ConflictError)


def test_audit_append_and_read(ingested_transactions, inv_repo: InvestigationsRepo) -> None:
    txn_id = ingested_transactions[0].transaction_id
    inv_a, inv_b = new_investigation_id(), new_investigation_id()
    first = inv_repo.append_audit(inv_a, txn_id, AuditEvent.INVESTIGATION_STARTED, "system", {"k": 1})
    inv_repo.append_audit(inv_b, txn_id, "investigation_started", "system", {})
    inv_repo.append_audit(
        inv_a,
        txn_id,
        AuditEvent.DECISION_RECORDED,
        "alice",
        {"decision": "approve", "at": datetime(2026, 1, 1)},
    )
    entries = inv_repo.audit(inv_a)
    assert [e.event for e in entries] == ["investigation_started", "decision_recorded"]
    assert entries[0].id == first and entries[0].details == {"k": 1}
    assert entries[1].actor == "alice"
    assert entries[1].details["at"].startswith("2026-01-01")
    assert entries[0].created_at.tzinfo is not None
    assert len(inv_repo.audit()) == 3
    latest_two = inv_repo.audit(limit=2)
    assert [e.investigation_id for e in latest_two] == [inv_b, inv_a]


def test_audit_log_is_append_only(db, ingested_transactions, inv_repo: InvestigationsRepo) -> None:
    inv_repo.append_audit(new_investigation_id(), ingested_transactions[0].transaction_id, "x", "system", {})
    assert not hasattr(inv_repo, "delete_audit") and not hasattr(inv_repo, "update_audit")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"), db.session() as conn:
        conn.execute("UPDATE audit_log SET actor = 'mallory'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"), db.session() as conn:
        conn.execute("DELETE FROM audit_log")
    assert len(inv_repo.audit()) == 1
