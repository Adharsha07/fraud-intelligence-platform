"""End-to-end flow with the real components (T40; AC1-AC11 end to end, AC12 offline suite).

CLI pipeline (subprocesses) -> real FastAPI app -> flagged queue -> detail -> scoring -> investigation
(LangGraph, template LLM, hashing-embedder RAG) -> human decision -> Markdown report -> audit log ->
retrain -> model versions. Tests in this module share one pipeline; the retrain test runs last and only
adds a version, so test order does not change the outcome of the other tests.
"""

from __future__ import annotations

import csv
import hashlib
import re
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from fraudintel.domain.investigation import RecommendedAction
from fraudintel.domain.scoring import RiskBand, risk_band_for
from fraudintel.ml.registry import ModelRegistry
from tests.e2e.conftest import (
    API,
    AUTH,
    DEAD_OLLAMA_URL,
    E2E,
    INVALID_RATE,
    N_TXNS,
    settings_from_env,
    wait_for_status,
)

LABEL_KEYS = {"is_fraud", "fraud_pattern"}


def _find_keys(obj: Any, keys: set[str]) -> set[str]:
    found: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in keys:
                found.add(k)
            found |= _find_keys(v, keys)
    elif isinstance(obj, list):
        for v in obj:
            found |= _find_keys(v, keys)
    return found


def _flagged(client: TestClient, limit: int = 20) -> list[dict[str, Any]]:
    r = client.get(f"{API}/transactions", params={"flagged": "true", "limit": limit}, headers=AUTH)
    assert r.status_code == 200, r.text
    return r.json()["items"]


def _audit(client: TestClient, inv_id: str) -> list[dict[str, Any]]:
    r = client.get(f"{API}/audit", params={"investigation_id": inv_id}, headers=AUTH)
    assert r.status_code == 200, r.text
    return r.json()["items"]


def _start(client: TestClient, txn_id: str) -> dict[str, Any]:
    r = client.post(f"{API}/investigations", json={"transaction_id": txn_id}, headers=AUTH)
    assert r.status_code == 202, r.text
    return r.json()


# ============================================================================ CLI pipeline (AC1-AC3, AC6 index)


def test_cli_generate_writes_requested_rows_and_fraud_rate(e2e: E2E) -> None:
    out = e2e.outputs["generate"]
    assert f"wrote {N_TXNS} transactions" in out.stdout
    with open(e2e.root / "data" / "raw" / "transactions.csv", newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    n_invalid = round(INVALID_RATE * N_TXNS)
    assert len(rows) == N_TXNS + n_invalid
    valid = rows[:N_TXNS]
    rate = sum(r["is_fraud"].strip().lower() in {"1", "true"} for r in valid) / N_TXNS
    assert abs(rate - 0.03) <= 0.02, rate  # AC1: within +-2 pp of the configured rate


def test_cli_generate_same_seed_is_identical(e2e: E2E) -> None:
    """AC1 across processes (how the CLI is actually used). Regression test for QA defect DEF-01:
    generator output depended on PYTHONHASHSEED (iteration over a frozenset of StrEnum values)."""
    a, b = e2e.root / "a.csv", e2e.root / "b.csv"
    e2e.cli("generate", "--n", "500", "--seed", "7", "--out", str(a))
    e2e.cli("generate", "--n", "500", "--seed", "7", "--out", str(b))
    digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()  # noqa: E731
    assert digest(a) == digest(b)


def test_cli_ingest_rejects_malformed_and_counts(e2e: E2E) -> None:
    report = e2e.outputs["ingest"].json_head()
    n_invalid = round(INVALID_RATE * N_TXNS)
    assert report["received"] == N_TXNS + n_invalid
    assert report["accepted"] == N_TXNS
    assert report["rejected"] == n_invalid
    joined = " ".join(" ".join(e["errors"]) for e in report["errors"])
    assert "amount" in joined and "currency" in joined and "transaction_id" in joined


def test_cli_ingest_is_idempotent_duplicates_counted(e2e: E2E) -> None:
    again = e2e.cli("ingest", str(e2e.root / "data" / "raw" / "transactions.csv")).json_head()
    assert again["accepted"] == 0
    assert again["duplicates"] == N_TXNS


def test_cli_train_produces_model_file_metrics_and_auc(e2e: E2E) -> None:
    metrics = e2e.outputs["train"].json_head()
    assert metrics["model_version"] == "v1"
    assert metrics["roc_auc"] >= 0.85  # AC3
    vdir = e2e.settings.models_dir / "v1"
    assert vdir.is_dir()
    files = {p.name for p in vdir.iterdir()}
    assert "metrics.json" in files
    assert any(
        p.suffix in {".joblib", ".json", ".pkl", ".ubj"} and p.name != "metrics.json" for p in vdir.iterdir()
    )


def test_cli_score_all_and_index(e2e: E2E) -> None:
    assert f"scored {N_TXNS} transactions" in e2e.outputs["score-all"].stdout
    idx = e2e.outputs["index-policies"].json_head()
    assert idx["documents"] == 10
    assert idx["chunks"] > 10
    assert idx["embedder"].startswith("hashing-")


# ============================================================================ API: health, queue, detail, scoring


def test_health_is_public_and_reports_components(client: TestClient) -> None:
    r = client.get(f"{API}/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["model_version"] is not None
    assert body["llm"]["provider"] == "template"
    assert body["policy_index"]["chunks"] > 0


def test_flagged_queue_detail_and_scoring(client: TestClient, e2e: E2E) -> None:
    r = client.get(f"{API}/transactions", params={"flagged": "true", "limit": 50}, headers=AUTH)
    assert r.status_code == 200
    page = r.json()
    assert page["total"] > 0 and page["items"]
    probs = [i["probability"] for i in page["items"]]
    assert probs == sorted(probs, reverse=True)
    assert all(i["flagged"] for i in page["items"])
    assert all(p >= e2e.settings.risk_medium_threshold for p in probs)
    assert not _find_keys(page, LABEL_KEYS), "ground-truth labels leaked in queue"

    txn_id = page["items"][0]["transaction_id"]
    detail = client.get(f"{API}/transactions/{txn_id}", headers=AUTH)
    assert detail.status_code == 200
    d = detail.json()
    assert d["transaction"]["transaction_id"] == txn_id
    assert d["score"] is not None and d["history"]["n_prior"] >= 0
    assert not _find_keys(d, LABEL_KEYS), "ground-truth labels leaked in detail"

    # AC4: stored-transaction scoring
    s = client.post(f"{API}/transactions/{txn_id}/score", headers=AUTH)
    assert s.status_code == 200, s.text
    score = s.json()
    assert 0.0 <= score["probability"] <= 1.0
    assert score["risk_band"] in {b.value for b in RiskBand}
    assert (
        score["risk_band"]
        == risk_band_for(
            score["probability"], e2e.settings.risk_medium_threshold, e2e.settings.risk_high_threshold
        ).value
    )
    assert len(score["top_contributions"]) >= 3
    assert all(c["feature"] and c["description"] for c in score["top_contributions"])

    # AC4: ad-hoc scoring of the same payload is deterministic and not persisted
    adhoc = client.post(f"{API}/score", json=d["transaction"], headers=AUTH)
    assert adhoc.status_code == 200, adhoc.text
    a = adhoc.json()
    assert a["probability"] == pytest.approx(score["probability"], abs=1e-9)
    assert len(a["top_contributions"]) >= 3


def test_adhoc_score_of_unseen_unicode_customer(client: TestClient) -> None:
    payload = {
        "transaction_id": "TXN-99999998",
        "customer_id": "CUST-999999",
        "merchant_id": "MER-00001",
        "merchant_category": "electronics",
        "amount": "12500.00",
        "currency": "USD",
        "timestamp": "2026-03-30T03:00:00+00:00",
        "channel": "ecommerce",
        "device_id": "DEV-ffffffff",
        "country": "BR",
        "latitude": -23.55,
        "longitude": -46.63,
    }
    r = client.post(f"{API}/score", json=payload, headers=AUTH)
    assert r.status_code == 200, r.text
    assert 0.0 <= r.json()["probability"] <= 1.0
    # not persisted
    assert client.get(f"{API}/transactions/TXN-99999998", headers=AUTH).status_code == 404


# ============================================================================ investigations (AC7, AC8)


def test_investigation_approve_journey(client: TestClient, e2e: E2E) -> None:
    txn_id = _flagged(client)[0]["transaction_id"]
    started = _start(client, txn_id)
    inv_id = started["investigation_id"]
    assert re.fullmatch(r"INV-[0-9a-f]{12}", inv_id)

    inv = wait_for_status(client, inv_id, {"awaiting_approval"})
    # AC7: recommendation + evidence, nothing finalised yet
    assert inv["recommendation"]["action"] in {a.value for a in RecommendedAction}
    assert inv["recommendation"]["rationale"]
    assert inv["evidence"], "no policy evidence retrieved"
    assert all(e["source"].endswith(".md") for e in inv["evidence"])
    assert inv["narrative"] and inv["narrative_source"] == "template"
    assert inv["decision"] is None and inv["final_action"] is None and inv["report_path"] is None
    assert len(inv["score"]["top_contributions"]) >= 3
    assert not _find_keys(inv, LABEL_KEYS)
    assert client.get(f"{API}/investigations/{inv_id}/report", headers=AUTH).status_code == 404
    events = [e["event"] for e in _audit(client, inv_id)]
    assert events == ["investigation_started", "awaiting_approval"]

    # duplicate start while active -> 409
    dup = client.post(f"{API}/investigations", json={"transaction_id": txn_id}, headers=AUTH)
    assert dup.status_code == 409

    # AC8: approve -> workflow resumes -> completed with report
    d = client.post(
        f"{API}/investigations/{inv_id}/decision",
        json={"decision": "approve", "analyst": "qa.analyst", "notes": "Confirmed with e2e test"},
        headers=AUTH,
    )
    assert d.status_code == 200, d.text
    done = d.json()
    assert done["status"] == "completed"
    assert done["decision"]["decision"] == "approve"
    assert done["final_action"] == inv["recommendation"]["action"]

    rep = client.get(f"{API}/investigations/{inv_id}/report", headers=AUTH)
    assert rep.status_code == 200
    assert rep.headers["content-type"].startswith("text/markdown")
    md = rep.text
    assert "## Decision" in md and "**APPROVE**" in md and "qa.analyst" in md
    assert f"| Final action | **{done['final_action']}** |" in md
    assert "## Model Score and SHAP Drivers" in md
    for c in inv["score"]["top_contributions"]:
        assert f"`{c['feature']}`" in md, f"SHAP driver {c['feature']} missing from report"
    assert "## Policy Evidence (citations)" in md
    for ev in inv["evidence"]:
        assert ev["source"] in md and ev["chunk_id"] in md
    assert not re.search(r"is_fraud|fraud_pattern", md)

    # AC8: decision in the audit log
    audit = _audit(client, inv_id)
    assert [e["event"] for e in audit] == [
        "investigation_started",
        "awaiting_approval",
        "decision_recorded",
        "report_generated",
    ]
    rec = audit[2]
    assert rec["actor"] == "qa.analyst"
    assert rec["details"]["decision"] == "approve"
    assert rec["details"]["final_action"] == done["final_action"]

    # deciding twice -> 409
    again = client.post(
        f"{API}/investigations/{inv_id}/decision",
        json={"decision": "approve", "analyst": "qa.analyst"},
        headers=AUTH,
    )
    assert again.status_code == 409

    # detail now lists the investigation
    det = client.get(f"{API}/transactions/{txn_id}", headers=AUTH).json()
    assert any(i["investigation_id"] == inv_id and i["status"] == "completed" for i in det["investigations"])


def test_investigation_reject_journey(client: TestClient) -> None:
    txn_id = _flagged(client)[1]["transaction_id"]
    inv_id = _start(client, txn_id)["investigation_id"]
    inv = wait_for_status(client, inv_id, {"awaiting_approval"})

    # reject without sufficient notes -> 422, still awaiting
    bad = client.post(
        f"{API}/investigations/{inv_id}/decision",
        json={"decision": "reject", "analyst": "qa.analyst", "notes": "no"},
        headers=AUTH,
    )
    assert bad.status_code == 422
    assert client.get(f"{API}/investigations/{inv_id}", headers=AUTH).json()["status"] == "awaiting_approval"

    d = client.post(
        f"{API}/investigations/{inv_id}/decision",
        json={"decision": "reject", "analyst": "qa.lead", "notes": "False positive: customer travelling"},
        headers=AUTH,
    )
    assert d.status_code == 200, d.text
    done = d.json()
    assert done["status"] == "completed" and done["final_action"] == "clear"

    md = client.get(f"{API}/investigations/{inv_id}/report", headers=AUTH).text
    assert "**REJECT**" in md and "qa.lead" in md
    assert "False positive: customer travelling" in md
    assert f"| Recommended action | {inv['recommendation']['action']} |" in md
    assert "| Final action | **clear** |" in md
    for c in inv["score"]["top_contributions"]:
        assert f"`{c['feature']}`" in md
    for ev in inv["evidence"]:
        assert ev["source"] in md

    audit = _audit(client, inv_id)
    decision = [e for e in audit if e["event"] == "decision_recorded"]
    assert len(decision) == 1
    assert decision[0]["actor"] == "qa.lead" and decision[0]["details"]["decision"] == "reject"

    listing = client.get(f"{API}/investigations", params={"status": "completed"}, headers=AUTH).json()
    assert any(i["investigation_id"] == inv_id for i in listing["items"])


def test_override_decision_requires_final_action(client: TestClient) -> None:
    txn_id = _flagged(client)[2]["transaction_id"]
    inv_id = _start(client, txn_id)["investigation_id"]
    wait_for_status(client, inv_id, {"awaiting_approval"})
    missing = client.post(
        f"{API}/investigations/{inv_id}/decision",
        json={"decision": "override", "analyst": "qa.analyst", "notes": "override"},
        headers=AUTH,
    )
    assert missing.status_code == 422
    ok = client.post(
        f"{API}/investigations/{inv_id}/decision",
        json={
            "decision": "override",
            "analyst": "qa.analyst",
            "notes": "override",
            "final_action": "monitor",
        },
        headers=AUTH,
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["final_action"] == "monitor"


def test_low_risk_transaction_investigation_clears_or_monitors(client: TestClient) -> None:
    r = client.get(f"{API}/transactions", params={"risk_band": "low", "limit": 1}, headers=AUTH)
    assert r.status_code == 200
    txn_id = r.json()["items"][0]["transaction_id"]
    inv_id = _start(client, txn_id)["investigation_id"]
    inv = wait_for_status(client, inv_id, {"awaiting_approval"})
    assert inv["score"]["risk_band"] == "low"
    assert inv["recommendation"]["action"] in {"clear", "monitor"}


def test_workflow_falls_back_when_ollama_provider_unreachable(e2e: E2E) -> None:
    """AC9 end to end: llm_provider=ollama but the server is down -> template narrative, still completes."""
    settings = settings_from_env(e2e.env, llm_provider="ollama", ollama_base_url=DEAD_OLLAMA_URL)
    from fraudintel.api.main import create_app

    with TestClient(create_app(settings)) as c:
        txn_id = _flagged(c)[3]["transaction_id"]
        inv_id = _start(c, txn_id)["investigation_id"]
        inv = wait_for_status(c, inv_id, {"awaiting_approval"})
        assert inv["narrative_source"] == "template"
        assert inv["recommendation"] is not None
        d = c.post(
            f"{API}/investigations/{inv_id}/decision",
            json={"decision": "approve", "analyst": "qa.analyst"},
            headers=AUTH,
        )
        assert d.status_code == 200 and d.json()["status"] == "completed"


# ============================================================================ policies (AC6)


def test_policy_search_account_takeover_returns_ato_policy(client: TestClient) -> None:
    r = client.get(f"{API}/policies/search", params={"q": "account takeover", "k": 4}, headers=AUTH)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["results"], "no results"
    sources = [x["source"] for x in body["results"]]
    assert sources[0] == "account_takeover_policy.md", sources
    assert all(x["source"] and x["chunk_id"] and x["text"] for x in body["results"])
    assert body["retrieval_mode"] in {"vector", "lexical"}


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("card testing many small transactions", "card_testing_policy.md"),
        ("impossible travel geo velocity", "geo_velocity_policy.md"),
        ("suspicious activity report SAR escalation", "escalation_and_sar_policy.md"),
    ],
)
def test_policy_search_other_patterns(client: TestClient, query: str, expected: str) -> None:
    r = client.get(f"{API}/policies/search", params={"q": query, "k": 4}, headers=AUTH)
    assert r.status_code == 200
    assert expected in [x["source"] for x in r.json()["results"]]


def test_policy_list(client: TestClient) -> None:
    r = client.get(f"{API}/policies", headers=AUTH)
    assert r.status_code == 200
    docs = {d["source"] for d in r.json()["documents"]}
    assert "account_takeover_policy.md" in docs and len(docs) == 10


# ============================================================================ auth + validation (AC10)


MUTATING = [
    ("post", f"{API}/transactions/TXN-00000001/score", None),
    ("post", f"{API}/score", {"transaction_id": "TXN-00000001"}),
    ("post", f"{API}/investigations", {"transaction_id": "TXN-00000001"}),
    ("post", f"{API}/investigations/INV-0123456789ab/decision", {"decision": "approve", "analyst": "x"}),
    ("post", f"{API}/transactions/ingest", {"records": [{"transaction_id": "TXN-00000001"}]}),
]
READS = [
    ("get", f"{API}/transactions", None),
    ("get", f"{API}/transactions/TXN-00000001", None),
    ("get", f"{API}/model/metrics", None),
    ("get", f"{API}/model/versions", None),
    ("get", f"{API}/policies/search?q=account+takeover", None),
    ("get", f"{API}/audit", None),
    ("get", f"{API}/investigations", None),
]


@pytest.mark.parametrize(("method", "url", "body"), MUTATING + READS)
def test_missing_key_401_wrong_key_403(client: TestClient, method: str, url: str, body: Any) -> None:
    kw: dict[str, Any] = {"json": body} if body is not None else {}
    r = getattr(client, method)(url, **kw)
    assert r.status_code == 401, r.text
    r = getattr(client, method)(url, headers={"X-API-Key": "wrong-key"}, **kw)
    assert r.status_code == 403, r.text
    r = getattr(client, method)(url, headers={"X-API-Key": ""}, **kw)
    assert r.status_code == 401


def test_no_state_change_without_key(client: TestClient) -> None:
    before = client.get(f"{API}/investigations", headers=AUTH).json()["total"]
    txn_id = _flagged(client)[5]["transaction_id"]
    r = client.post(f"{API}/investigations", json={"transaction_id": txn_id}, headers={"X-API-Key": "nope"})
    assert r.status_code == 403
    assert client.get(f"{API}/investigations", headers=AUTH).json()["total"] == before


def _valid_payload(**overrides: Any) -> dict[str, Any]:
    p: dict[str, Any] = {
        "transaction_id": "TXN-99999997",
        "customer_id": "CUST-000001",
        "merchant_id": "MER-00001",
        "merchant_category": "grocery",
        "amount": "10.00",
        "currency": "USD",
        "timestamp": "2026-03-01T10:00:00+00:00",
        "channel": "card_present",
        "device_id": "DEV-0000abcd",
        "country": "US",
        "latitude": 40.7,
        "longitude": -74.0,
    }
    p.update(overrides)
    return p


@pytest.mark.parametrize(
    "payload",
    [
        _valid_payload(amount="-5"),
        _valid_payload(amount="0"),
        _valid_payload(currency="XXX"),
        _valid_payload(transaction_id="bad-id"),
        _valid_payload(timestamp="2026-03-01T10:00:00"),  # naive
        _valid_payload(latitude=123.0),
        _valid_payload(merchant_category="casino_☃"),
        _valid_payload(unexpected_field="x"),
        {k: v for k, v in _valid_payload().items() if k != "amount"},
        {},
    ],
)
def test_score_validation_422(client: TestClient, payload: dict[str, Any]) -> None:
    r = client.post(f"{API}/score", json=payload, headers=AUTH)
    assert r.status_code == 422, r.text


@pytest.mark.parametrize(
    ("method", "url", "body"),
    [
        ("post", f"{API}/investigations", {"transaction_id": "nope"}),
        ("post", f"{API}/investigations", {}),
        ("post", f"{API}/investigations/INV-0123456789ab/decision", {"decision": "maybe", "analyst": "x"}),
        (
            "post",
            f"{API}/investigations/INV-0123456789ab/decision",
            {"decision": "approve", "analyst": "<script>"},
        ),
        ("get", f"{API}/policies/search?q=ab", None),
        ("get", f"{API}/policies/search?q=account&k=0", None),
        ("get", f"{API}/transactions?limit=0", None),
        ("get", f"{API}/transactions?limit=501", None),
        ("get", f"{API}/transactions?risk_band=extreme", None),
        ("get", f"{API}/transactions/not-an-id", None),
        ("get", f"{API}/investigations/INV-xyz", None),
        ("post", f"{API}/transactions/ingest", {"records": []}),
    ],
)
def test_other_validation_422(client: TestClient, method: str, url: str, body: Any) -> None:
    kw: dict[str, Any] = {"json": body} if body is not None else {}
    r = getattr(client, method)(url, headers=AUTH, **kw)
    assert r.status_code == 422, r.text


def test_unknown_ids_404(client: TestClient) -> None:
    assert client.get(f"{API}/transactions/TXN-99999990", headers=AUTH).status_code == 404
    assert client.post(f"{API}/transactions/TXN-99999990/score", headers=AUTH).status_code == 404
    assert client.get(f"{API}/investigations/INV-0123456789ab", headers=AUTH).status_code == 404
    r = client.post(f"{API}/investigations", json={"transaction_id": "TXN-99999990"}, headers=AUTH)
    assert r.status_code == 404


def test_api_ingest_endpoint_real(client: TestClient) -> None:
    good = _valid_payload(transaction_id="TXN-99999991")
    bad = _valid_payload(transaction_id="TXN-99999992", amount="-1")
    r = client.post(f"{API}/transactions/ingest", json={"records": [good, bad]}, headers=AUTH)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["received"] == 2 and body["accepted"] == 1 and body["rejected"] == 1
    assert client.get(f"{API}/transactions/TXN-99999991", headers=AUTH).status_code == 200
    assert client.get(f"{API}/transactions/TXN-99999992", headers=AUTH).status_code == 404


# ============================================================================ UI client against the real API (AC11)


class _ForwardToTestClient(httpx.BaseTransport):
    """httpx transport that forwards each request to the in-process TestClient (the real app)."""

    def __init__(self, client: TestClient) -> None:
        self.client = client

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url.raw_path.decode("ascii")
        r = self.client.request(request.method, url, headers=dict(request.headers), content=request.read())
        return httpx.Response(r.status_code, headers=r.headers, content=r.content)


def test_ui_api_client_against_real_api(client: TestClient) -> None:
    """The Streamlit UI's only API module, driven through the real app (no fake API)."""
    from ui.api_client import ApiClient, ApiError

    transport = _ForwardToTestClient(client)
    ui = ApiClient(f"http://testserver{API}", AUTH["X-API-Key"], transport=transport)
    assert ui.health()["status"] == "ok"
    queue = ui.list_transactions(flagged=True, limit=10)
    assert queue["items"]
    txn_id = queue["items"][6]["transaction_id"]
    assert ui.get_transaction(txn_id)["transaction"]["transaction_id"] == txn_id
    assert len(ui.score_transaction(txn_id)["top_contributions"]) >= 3
    assert ui.model_metrics()["roc_auc"] >= 0.85
    assert ui.model_versions()["versions"]
    assert ui.search_policies("account takeover")["results"][0]["source"] == "account_takeover_policy.md"
    started = ui.start_investigation(txn_id)
    assert started["created"] is True
    inv_id = started["investigation"]["investigation_id"]
    inv = wait_for_status(client, inv_id, {"awaiting_approval"})
    assert inv["recommendation"]
    ui.decide(inv_id, decision="approve", analyst="ui.analyst")
    report = ui.get_report(inv_id)
    assert "**APPROVE**" in report and "ui.analyst" in report
    assert any(e["event"] == "decision_recorded" for e in ui.audit(inv_id))

    bad = ApiClient(f"http://testserver{API}", "wrong-key", transport=transport)
    with pytest.raises(ApiError) as exc:
        bad.list_transactions()
    assert exc.value.status_code == 403
    assert "wrong-key" not in exc.value.message


# ============================================================================ retrain + versions (AC5) - keep last


def test_retrain_creates_new_version_prior_retained(client: TestClient, e2e: E2E) -> None:
    before = client.get(f"{API}/model/versions", headers=AUTH).json()
    assert [v["model_version"] for v in before["versions"]] == ["v1"]
    out = e2e.cli("retrain")
    assert "model v2" in out.stdout, out.stdout
    reg = ModelRegistry(e2e.settings.models_dir)
    assert reg.versions() == ["v1", "v2"]
    assert (e2e.settings.models_dir / "v1" / "metrics.json").is_file()
    assert (e2e.settings.models_dir / "v2" / "metrics.json").is_file()

    after = client.get(f"{API}/model/versions", headers=AUTH)
    assert after.status_code == 200
    body = after.json()
    versions = [v["model_version"] for v in body["versions"]]
    assert versions == ["v1", "v2"]
    assert body["current"] in {"v1", "v2"}
    for v in body["versions"]:
        assert 0.0 <= v["roc_auc"] <= 1.0 and v["n_train"] > 0
    m1 = client.get(f"{API}/model/metrics", params={"version": "v1"}, headers=AUTH)
    assert m1.status_code == 200 and m1.json()["model_version"] == "v1"

    # forced promotion -> v3 current, the API picks it up without restart
    e2e.cli("retrain", "--promote", "always")
    cur = client.get(f"{API}/model/versions", headers=AUTH).json()
    assert cur["current"] == "v3"
    assert [v["model_version"] for v in cur["versions"]] == ["v1", "v2", "v3"]
    txn_id = _flagged(client)[0]["transaction_id"]
    s = client.post(f"{API}/transactions/{txn_id}/score", headers=AUTH).json()
    assert s["model_version"] == "v3"
    assert client.get(f"{API}/health").json()["model_version"] == "v3"


def test_decimal_amount_roundtrip_in_detail(client: TestClient) -> None:
    txn_id = _flagged(client)[0]["transaction_id"]
    amount = client.get(f"{API}/transactions/{txn_id}", headers=AUTH).json()["transaction"]["amount"]
    assert Decimal(str(amount)) > 0
