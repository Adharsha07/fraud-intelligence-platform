"""Investigation lifecycle over HTTP (AC7, AC8 API side): 202 start -> awaiting -> decision -> report, audit."""

from __future__ import annotations

import sys
import types
from typing import Any

import pytest
from fastapi.testclient import TestClient

from fraudintel.config import Settings
from fraudintel.domain.investigation import Investigation, InvestigationStatus
from fraudintel.domain.transaction import Transaction
from fraudintel.errors import ModelNotTrainedError
from fraudintel.storage.investigations_repo import InvestigationsRepo
from tests.api.conftest import API, AUTH, Fakes

TXN = "TXN-00000001"


def _start(client: TestClient, txn: str = TXN) -> dict[str, Any]:
    r = client.post(f"{API}/investigations", json={"transaction_id": txn}, headers=AUTH)
    assert r.status_code == 202, r.text
    return r.json()


def _awaiting(client: TestClient, txn: str = TXN) -> str:
    inv_id = _start(client, txn)["investigation_id"]
    body = client.get(f"{API}/investigations/{inv_id}", headers=AUTH).json()
    assert body["status"] == "awaiting_approval"
    return inv_id


def _decide(client: TestClient, inv_id: str, **body: Any):
    return client.post(f"{API}/investigations/{inv_id}/decision", json=body, headers=AUTH)


def test_start_returns_202_running_then_awaiting(
    client: TestClient, fakes: Fakes, ingested_transactions: list[Transaction]
) -> None:
    started = _start(client)
    assert started["status"] == "running"
    assert started["transaction_id"] == TXN
    inv_id = started["investigation_id"]
    assert fakes.service.run_calls == [inv_id]  # background task ran after the response

    body = client.get(f"{API}/investigations/{inv_id}", headers=AUTH).json()
    assert body["status"] == "awaiting_approval"
    assert body["recommendation"]["action"] == "block_card_and_contact_customer"
    assert len(body["evidence"]) >= 1
    assert len(body["score"]["top_contributions"]) >= 3
    # ground-truth-looking keys are scrubbed from free-form dicts
    assert body["history_summary"] == {"n_prior": 4, "nested": [{}]}


def test_start_unknown_txn_404(
    client: TestClient, fakes: Fakes, ingested_transactions: list[Transaction]
) -> None:
    r = client.post(f"{API}/investigations", json={"transaction_id": "TXN-00000999"}, headers=AUTH)
    assert r.status_code == 404
    assert fakes.service.run_calls == []


@pytest.mark.parametrize(
    "payload", [{}, {"transaction_id": "TXN-1"}, {"transaction_id": TXN, "extra": 1}, {"transaction_id": 5}]
)
def test_start_validation_422(client: TestClient, payload: dict[str, Any]) -> None:
    assert client.post(f"{API}/investigations", json=payload, headers=AUTH).status_code == 422


def test_start_twice_409_with_existing_id(
    client: TestClient, ingested_transactions: list[Transaction]
) -> None:
    inv_id = _awaiting(client)
    r = client.post(f"{API}/investigations", json={"transaction_id": TXN}, headers=AUTH)
    assert r.status_code == 409
    body = r.json()
    assert body["code"] == "conflict"
    assert body["investigation_id"] == inv_id
    assert inv_id in body["detail"]


def test_start_409_when_service_returns_existing_active(
    client: TestClient,
    fakes: Fakes,
    inv_repo: InvestigationsRepo,
    ingested_transactions: list[Transaction],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Race: the pre-check sees nothing, but the idempotent service returns an existing active one."""
    existing = Investigation(
        investigation_id="INV-bbbbbbbbbbbb", transaction_id=TXN, status=InvestigationStatus.AWAITING_APPROVAL
    )
    monkeypatch.setattr(inv_repo, "active_for_txn", lambda _tid: None)
    monkeypatch.setattr(fakes.service, "create", lambda _tid: existing)
    r = client.post(f"{API}/investigations", json={"transaction_id": TXN}, headers=AUTH)
    assert r.status_code == 409
    assert r.json()["investigation_id"] == "INV-bbbbbbbbbbbb"
    assert fakes.service.run_calls == []


def test_start_503_without_model(
    client: TestClient, fakes: Fakes, ingested_transactions: list[Transaction], wired_app
) -> None:
    from fraudintel.api import deps

    def _raise() -> None:
        raise ModelNotTrainedError("No trained model is available.")

    wired_app.dependency_overrides[deps.get_investigation_service] = _raise
    r = client.post(f"{API}/investigations", json={"transaction_id": TXN}, headers=AUTH)
    assert r.status_code == 503 and r.json()["code"] == "model_not_trained"


def test_background_crash_marks_failed(
    client: TestClient, fakes: Fakes, ingested_transactions: list[Transaction]
) -> None:
    fakes.service.run_error = RuntimeError("graph exploded with secret detail")
    inv_id = _start(client)["investigation_id"]
    body = client.get(f"{API}/investigations/{inv_id}", headers=AUTH).json()
    assert body["status"] == "failed"
    assert body["error"] == "investigation failed: RuntimeError"
    assert "secret" not in body["error"]
    audit = client.get(f"{API}/audit", params={"investigation_id": inv_id}, headers=AUTH).json()["items"]
    assert [e["event"] for e in audit] == ["investigation_started", "investigation_failed"]
    # a failed investigation is not active -> a new one can be started
    fakes.service.run_error = None
    assert _start(client)["investigation_id"] != inv_id


def test_list_investigations(client: TestClient, ingested_transactions: list[Transaction]) -> None:
    a = _awaiting(client, "TXN-00000001")
    b = _awaiting(client, "TXN-00000002")
    assert _decide(client, a, decision="approve", analyst="alice").status_code == 200

    body = client.get(f"{API}/investigations", headers=AUTH).json()
    assert body["total"] == 2 and {i["investigation_id"] for i in body["items"]} == {a, b}
    waiting = client.get(f"{API}/investigations", params={"status": "awaiting_approval"}, headers=AUTH).json()
    assert [i["investigation_id"] for i in waiting["items"]] == [b] and waiting["total"] == 1
    page = client.get(f"{API}/investigations", params={"limit": 1}, headers=AUTH).json()
    assert len(page["items"]) == 1 and page["total"] == 2
    assert client.get(f"{API}/investigations", params={"status": "bogus"}, headers=AUTH).status_code == 422
    assert client.get(f"{API}/investigations", params={"limit": 0}, headers=AUTH).status_code == 422


def test_get_investigation_404_422(client: TestClient) -> None:
    assert client.get(f"{API}/investigations/INV-000000000000", headers=AUTH).status_code == 404
    assert client.get(f"{API}/investigations/INV-XYZ", headers=AUTH).status_code == 422


# ----------------------------------------------------------------------------- decisions


@pytest.mark.parametrize(
    ("body", "final_action"),
    [
        ({"decision": "approve", "analyst": "alice"}, "block_card_and_contact_customer"),
        ({"decision": "reject", "analyst": "bob", "notes": "Customer confirmed purchase"}, "clear"),
        ({"decision": "override", "analyst": "carol", "final_action": "monitor"}, "monitor"),
    ],
)
def test_decision_completes_and_report_downloads(
    client: TestClient,
    tmp_settings: Settings,
    ingested_transactions: list[Transaction],
    body: dict[str, Any],
    final_action: str,
) -> None:
    inv_id = _awaiting(client)
    r = _decide(client, inv_id, **body)
    assert r.status_code == 200, r.text
    done = r.json()
    assert done["status"] == "completed"
    assert done["final_action"] == final_action
    assert done["decision"]["decision"] == body["decision"]
    assert done["decision"]["analyst"] == body["analyst"]
    assert done["report_path"]

    report = client.get(f"{API}/investigations/{inv_id}/report", headers=AUTH)
    assert report.status_code == 200
    assert report.headers["content-type"].startswith("text/markdown")
    assert report.headers["content-disposition"] == f'attachment; filename="{inv_id}.md"'
    assert f"Final action: {final_action}" in report.text

    inline = client.get(f"{API}/investigations/{inv_id}/report", params={"inline": "true"}, headers=AUTH)
    assert inline.headers["content-disposition"].startswith("inline;")

    audit = client.get(f"{API}/audit", params={"investigation_id": inv_id}, headers=AUTH).json()["items"]
    events = [e["event"] for e in audit]
    assert events == ["investigation_started", "awaiting_approval", "decision_recorded", "report_generated"]
    assert audit[2]["actor"] == body["analyst"]


def test_second_decision_409(client: TestClient, ingested_transactions: list[Transaction]) -> None:
    inv_id = _awaiting(client)
    assert _decide(client, inv_id, decision="approve", analyst="alice").status_code == 200
    r = _decide(client, inv_id, decision="reject", analyst="bob", notes="changed my mind")
    assert r.status_code == 409 and r.json()["code"] == "conflict"


def test_decision_on_running_or_failed_409(
    client: TestClient, inv_repo: InvestigationsRepo, ingested_transactions: list[Transaction]
) -> None:
    for i, status in enumerate((InvestigationStatus.RUNNING, InvestigationStatus.FAILED)):
        inv = Investigation(investigation_id=f"INV-00000000000{i}", transaction_id=TXN, status=status)
        inv_repo.save(inv)
        r = _decide(client, inv.investigation_id, decision="approve", analyst="alice")
        assert r.status_code == 409, status


def test_decision_unknown_404(client: TestClient) -> None:
    r = _decide(client, "INV-ffffffffffff", decision="approve", analyst="alice")
    assert r.status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"decision": "override", "analyst": "alice"},  # override without final_action
        {"decision": "reject", "analyst": "alice"},  # reject without notes
        {"decision": "reject", "analyst": "alice", "notes": "  no  "},  # notes too short after strip
        {"decision": "approve", "analyst": "alice", "final_action": "monitor"},  # final_action w/o override
        {"decision": "approve", "analyst": ""},
        {"decision": "approve", "analyst": "<script>"},
        {"decision": "approve", "analyst": "a" * 65},
        {"decision": "approve", "analyst": "alice", "notes": "x" * 2001},
        {"decision": "escalate", "analyst": "alice"},
        {"decision": "override", "analyst": "alice", "final_action": "nuke"},
        {"decision": "approve", "analyst": "alice", "decided_at": "2026-01-01T00:00:00Z"},
        {"analyst": "alice"},
    ],
)
def test_decision_validation_422(
    client: TestClient, ingested_transactions: list[Transaction], body: dict[str, Any]
) -> None:
    inv_id = _awaiting(client)
    r = _decide(client, inv_id, **body)
    assert r.status_code == 422, (body, r.text)
    # still awaiting: invalid input never reaches the service
    assert client.get(f"{API}/investigations/{inv_id}", headers=AUTH).json()["status"] == "awaiting_approval"


# ----------------------------------------------------------------------------- report


def test_report_404_until_completed(client: TestClient, ingested_transactions: list[Transaction]) -> None:
    inv_id = _awaiting(client)
    r = client.get(f"{API}/investigations/{inv_id}/report", headers=AUTH)
    assert r.status_code == 404 and "not completed" in r.json()["detail"]
    assert client.get(f"{API}/investigations/INV-ffffffffffff/report", headers=AUTH).status_code == 404


def test_report_path_outside_reports_dir_is_never_served(
    client: TestClient,
    tmp_settings: Settings,
    inv_repo: InvestigationsRepo,
    ingested_transactions: list[Transaction],
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inv_id = _awaiting(client)
    assert _decide(client, inv_id, decision="approve", analyst="alice").status_code == 200
    secret = tmp_path / "outside.md"
    secret.write_text("TOP SECRET OUTSIDE FILE", encoding="utf-8")
    tampered = inv_repo.get(inv_id).model_copy(update={"report_path": str(secret)})  # type: ignore[union-attr]
    inv_repo.save(tampered)
    # Make the re-render fallback unavailable (None in sys.modules -> ImportError) for determinism.
    monkeypatch.setitem(sys.modules, "fraudintel.reports.markdown", None)
    r = client.get(f"{API}/investigations/{inv_id}/report", headers=AUTH)
    assert r.status_code == 404
    assert "TOP SECRET" not in r.text


def test_report_rerendered_when_file_missing(
    client: TestClient,
    tmp_settings: Settings,
    ingested_transactions: list[Transaction],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inv_id = _awaiting(client)
    done = _decide(client, inv_id, decision="approve", analyst="alice").json()
    (tmp_settings.reports_dir / f"{inv_id}.md").unlink()
    assert done["report_path"]

    fake_mod = types.ModuleType("fraudintel.reports.markdown")
    fake_mod.render_report = lambda inv, txn: f"# re-rendered {inv.investigation_id}"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fraudintel.reports.markdown", fake_mod)
    r = client.get(f"{API}/investigations/{inv_id}/report", headers=AUTH)
    assert r.status_code == 200 and r.text == f"# re-rendered {inv_id}"


# ----------------------------------------------------------------------------- audit


def test_audit_listing_and_validation(client: TestClient, ingested_transactions: list[Transaction]) -> None:
    a = _awaiting(client, "TXN-00000001")
    _awaiting(client, "TXN-00000002")
    all_items = client.get(f"{API}/audit", headers=AUTH).json()["items"]
    assert len(all_items) == 4
    ids = [e["id"] for e in all_items]
    assert ids == sorted(ids)  # chronological
    only_a = client.get(f"{API}/audit", params={"investigation_id": a}, headers=AUTH).json()["items"]
    assert {e["investigation_id"] for e in only_a} == {a}
    limited = client.get(f"{API}/audit", params={"limit": 1}, headers=AUTH).json()["items"]
    assert len(limited) == 1 and limited[0]["id"] == ids[-1]
    assert client.get(f"{API}/audit", params={"investigation_id": "x"}, headers=AUTH).status_code == 422
    assert client.get(f"{API}/audit", params={"limit": 0}, headers=AUTH).status_code == 422
