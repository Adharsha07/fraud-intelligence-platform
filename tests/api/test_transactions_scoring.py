"""Transactions (ingest / queue / detail) and scoring endpoints (AC4 API side, AC10 validation)."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from fraudintel.config import Settings
from fraudintel.domain.transaction import Transaction
from fraudintel.errors import ModelNotTrainedError
from fraudintel.storage.scores_repo import ScoresRepo
from tests.api.conftest import API, AUTH, Fakes, txn_payload

LABELS = ("is_fraud", "fraud_pattern")


# ----------------------------------------------------------------------------- ingest


def test_ingest_returns_report(client: TestClient, fakes: Fakes) -> None:
    records = [txn_payload(), {"amount": "-5"}]
    r = client.post(f"{API}/transactions/ingest", json={"records": records}, headers=AUTH)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["received"] == 2 and body["accepted"] == 1 and body["rejected"] == 1
    assert body["errors"][0]["row_index"] == 1
    assert fakes.ingest_calls == [records]


@pytest.mark.parametrize(
    "payload",
    [{"records": []}, {}, {"records": "nope"}, {"records": [1, 2]}, {"records": [{}], "extra": 1}],
)
def test_ingest_invalid_body_422(client: TestClient, payload: object) -> None:
    r = client.post(f"{API}/transactions/ingest", json=payload, headers=AUTH)
    assert r.status_code == 422


def test_ingest_over_record_limit_413(client: TestClient, fakes: Fakes) -> None:
    r = client.post(f"{API}/transactions/ingest", json={"records": [{}] * 5001}, headers=AUTH)
    assert r.status_code == 413
    assert r.json()["code"] == "payload_too_large"
    assert fakes.ingest_calls == []
    r = client.post(f"{API}/transactions/ingest", json={"records": [{}] * 5000}, headers=AUTH)
    assert r.status_code == 200


def test_ingest_with_real_ingestion(raw_client: TestClient, tmp_settings: Settings) -> None:
    """Uses ``fraudintel.data.ingest`` when present (eng-a); skipped otherwise."""
    pytest.importorskip("fraudintel.data.ingest")
    records = [txn_payload(), txn_payload(), txn_payload(transaction_id="TXN-1", amount="-1")]
    r = raw_client.post(f"{API}/transactions/ingest", json={"records": records}, headers=AUTH)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["received"] == 3
    assert body["accepted"] == 1 and body["duplicates"] == 1 and body["rejected"] == 1
    detail = raw_client.get(f"{API}/transactions/TXN-99999999", headers=AUTH)
    assert detail.status_code == 200


# ----------------------------------------------------------------------------- list


def test_list_sorted_by_probability_without_labels(client: TestClient, seeded: list[Transaction]) -> None:
    r = client.get(f"{API}/transactions", headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 5 and body["limit"] == 50 and body["offset"] == 0
    probs = [item["probability"] for item in body["items"]]
    assert probs[:3] == [0.95, 0.5, 0.1]
    assert probs[3:] == [None, None]
    assert body["items"][0]["risk_band"] == "high" and body["items"][0]["flagged"] is True
    for item in body["items"]:
        for label in LABELS:
            assert label not in item


def test_list_filters_and_pagination(client: TestClient, seeded: list[Transaction]) -> None:
    flagged = client.get(f"{API}/transactions", params={"flagged": "true"}, headers=AUTH).json()
    assert flagged["total"] == 2
    assert {i["risk_band"] for i in flagged["items"]} == {"high", "medium"}
    low = client.get(f"{API}/transactions", params={"risk_band": "low"}, headers=AUTH).json()
    assert [i["probability"] for i in low["items"]] == [0.1]
    page = client.get(f"{API}/transactions", params={"limit": 2, "offset": 1}, headers=AUTH).json()
    assert page["total"] == 5 and len(page["items"]) == 2
    assert page["items"][0]["probability"] == 0.5


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 501}, {"offset": -1}, {"risk_band": "extreme"}, {"flagged": "maybe"}],
)
def test_list_invalid_query_422(client: TestClient, params: dict[str, object]) -> None:
    assert client.get(f"{API}/transactions", params=params, headers=AUTH).status_code == 422


# ----------------------------------------------------------------------------- detail


def test_detail_with_score_history_and_no_labels(
    client: TestClient,
    txn_repo,
    make_transaction: Callable[..., Transaction],
    scores_repo: ScoresRepo,
    make_score_result,
) -> None:
    txns = [
        make_transaction(is_fraud=True, fraud_pattern="account_takeover", country=c, device_id=d)
        for c, d in [("US", "DEV-00000001"), ("GB", "DEV-00000002"), ("US", "DEV-00000001")]
    ]
    txn_repo.upsert_many(txns)
    target = txns[-1].transaction_id
    scores_repo.add(make_score_result(target, 0.8))
    r = client.get(f"{API}/transactions/{target}", headers=AUTH)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["transaction"]["transaction_id"] == target
    assert body["transaction"]["amount"] == "42.50"
    assert body["score"]["probability"] == 0.8
    assert len(body["score"]["top_contributions"]) >= 3
    h = body["history"]
    assert h["n_prior"] == 2 and h["last_30d_count"] == 2
    assert h["countries"] == ["GB", "US"] and h["devices"] == ["DEV-00000001", "DEV-00000002"]
    assert h["avg_amount"] == 42.5
    assert body["investigations"] == []
    for label in LABELS:
        assert label not in r.text


def test_detail_unscored_first_txn(client: TestClient, ingested_transactions: list[Transaction]) -> None:
    body = client.get(f"{API}/transactions/TXN-00000001", headers=AUTH).json()
    assert body["score"] is None
    assert body["history"]["n_prior"] == 0 and body["history"]["avg_amount"] is None


def test_detail_404_and_422(client: TestClient) -> None:
    r = client.get(f"{API}/transactions/TXN-12345678", headers=AUTH)
    assert r.status_code == 404 and r.json()["code"] == "not_found"
    assert client.get(f"{API}/transactions/TXN-1", headers=AUTH).status_code == 422
    assert client.get(f"{API}/transactions/..%2F..%2Fetc", headers=AUTH).status_code in (404, 422)


# ----------------------------------------------------------------------------- scoring


def test_score_stored_transaction_persists(
    client: TestClient, ingested_transactions: list[Transaction], scores_repo: ScoresRepo
) -> None:
    tid = ingested_transactions[0].transaction_id
    r = client.post(f"{API}/transactions/{tid}/score", headers=AUTH)
    assert r.status_code == 200, r.text
    body = r.json()
    assert 0.0 <= body["probability"] <= 1.0
    assert body["risk_band"] in {"low", "medium", "high"}
    assert len(body["top_contributions"]) >= 3
    assert {"feature", "value", "contribution", "description"} <= set(body["top_contributions"][0])
    assert scores_repo.latest(tid) is not None
    queue = client.get(f"{API}/transactions", params={"flagged": "true"}, headers=AUTH).json()
    assert queue["items"][0]["transaction_id"] == tid


def test_score_stored_404_422(client: TestClient) -> None:
    assert client.post(f"{API}/transactions/TXN-00000042/score", headers=AUTH).status_code == 404
    assert client.post(f"{API}/transactions/bogus/score", headers=AUTH).status_code == 422


def test_score_503_when_model_not_trained(client: TestClient, fakes: Fakes) -> None:
    fakes.scorer.error = ModelNotTrainedError("No trained model is available.")
    r = client.post(f"{API}/transactions/TXN-00000001/score", headers=AUTH)
    assert r.status_code == 503
    assert r.json() == {"detail": "No trained model is available.", "code": "model_not_trained"}
    r = client.post(f"{API}/score", json=txn_payload(), headers=AUTH)
    assert r.status_code == 503


def test_score_adhoc_not_persisted_labels_ignored(
    client: TestClient, fakes: Fakes, scores_repo: ScoresRepo
) -> None:
    payload = txn_payload(is_fraud=True, fraud_pattern="amount_spike")
    r = client.post(f"{API}/score", json=payload, headers=AUTH)
    assert r.status_code == 200, r.text
    assert r.json()["transaction_id"] == "TXN-99999999"
    assert len(r.json()["top_contributions"]) >= 3
    (txn, persist), *_ = fakes.scorer.adhoc_calls
    assert persist is False
    assert txn.is_fraud is None and txn.fraud_pattern is None
    assert scores_repo.latest("TXN-99999999") is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"amount": "-10"},
        {"amount": "0"},
        {"amount": "1.234"},
        {"currency": "XYZ"},
        {"timestamp": "2026-02-01T10:00:00"},  # naive
        {"timestamp": "2999-01-01T00:00:00+00:00"},  # future
        {"transaction_id": "123"},
        {"latitude": 91},
        {"channel": "pigeon"},
        {"unexpected": "field"},
    ],
)
def test_score_adhoc_validation_422(client: TestClient, fakes: Fakes, overrides: dict[str, object]) -> None:
    r = client.post(f"{API}/score", json=txn_payload(**overrides), headers=AUTH)
    assert r.status_code == 422, overrides
    assert fakes.scorer.adhoc_calls == []


def test_score_adhoc_missing_field_422(client: TestClient) -> None:
    payload = txn_payload()
    del payload["customer_id"]
    assert client.post(f"{API}/score", json=payload, headers=AUTH).status_code == 422


# ----------------------------------------------------------------------------- model


def test_model_metrics_current_and_versioned(client: TestClient) -> None:
    current = client.get(f"{API}/model/metrics", headers=AUTH)
    assert current.status_code == 200
    assert current.json()["model_version"] == "v2"
    assert current.json()["confusion_matrix"] == [[570, 12], [4, 14]]
    v1 = client.get(f"{API}/model/metrics", params={"version": "v1"}, headers=AUTH)
    assert v1.json()["model_version"] == "v1"
    assert client.get(f"{API}/model/metrics", params={"version": "v9"}, headers=AUTH).status_code == 404
    assert client.get(f"{API}/model/metrics", params={"version": "../x"}, headers=AUTH).status_code == 422


def test_model_versions(client: TestClient) -> None:
    body = client.get(f"{API}/model/versions", headers=AUTH).json()
    assert body["current"] == "v2"
    assert [v["model_version"] for v in body["versions"]] == ["v1", "v2"]


def test_model_metrics_503_when_untrained(client: TestClient, fakes: Fakes) -> None:
    fakes.registry.current = None
    fakes.registry.versions = []
    r = client.get(f"{API}/model/metrics", headers=AUTH)
    assert r.status_code == 503 and r.json()["code"] == "model_not_trained"
    assert client.get(f"{API}/model/versions", headers=AUTH).json() == {"current": None, "versions": []}


# ----------------------------------------------------------------------------- policies


def test_policy_search(client: TestClient, fakes: Fakes) -> None:
    r = client.get(f"{API}/policies/search", params={"q": "  account takeover  ", "k": 1}, headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert body["query"] == "account takeover"
    assert body["retrieval_mode"] == "lexical"
    assert len(body["results"]) == 1
    assert body["results"][0]["source"] == "account_takeover_policy.md"
    assert fakes.retriever.calls == [("account takeover", 1)]


def test_policy_search_empty_index(client: TestClient, fakes: Fakes) -> None:
    fakes.retriever.results = []
    body = client.get(f"{API}/policies/search", params={"q": "anything"}, headers=AUTH).json()
    assert body == {"query": "anything", "results": [], "retrieval_mode": None}


@pytest.mark.parametrize(
    "params", [{}, {"q": "ab"}, {"q": "x" * 501}, {"q": "abc", "k": 0}, {"q": "abc", "k": 11}]
)
def test_policy_search_validation(client: TestClient, params: dict[str, object]) -> None:
    assert client.get(f"{API}/policies/search", params=params, headers=AUTH).status_code == 422


def test_policy_search_whitespace_query_returns_nothing(client: TestClient, fakes: Fakes) -> None:
    body = client.get(f"{API}/policies/search", params={"q": "  a  "}, headers=AUTH).json()
    assert body["results"] == [] and fakes.retriever.calls == []


def test_policy_list_uses_index(client: TestClient, chunks_repo) -> None:
    import numpy as np

    from fraudintel.storage.policy_chunks_repo import ChunkRow

    vec = np.ones(4, dtype=np.float32) / 2.0
    rows = [
        ChunkRow("ato#a-0", "ato.md", "Account Takeover", "A", "text a", embedding=vec),
        ChunkRow("ato#b-0", "ato.md", "Account Takeover", "B", "text b", embedding=vec),
        ChunkRow("aml#a-0", "aml.md", "AML", "A", "text c", embedding=vec),
    ]
    chunks_repo.replace_all(rows, embedder="hashing-4", dim=4)
    body = client.get(f"{API}/policies", headers=AUTH).json()
    docs = {d["source"]: d for d in body["documents"]}
    assert docs["ato.md"]["n_chunks"] == 2 and docs["aml.md"]["title"] == "AML"
    health = client.get(f"{API}/health").json()
    assert health["policy_index"] == {"chunks": 3, "embedder": "hashing-4"}


def test_policy_search_real_retriever_lexical(raw_client: TestClient) -> None:
    """Without overrides the real retriever (if present) handles an empty index gracefully."""
    pytest.importorskip("fraudintel.rag.retriever")
    r = raw_client.get(f"{API}/policies/search", params={"q": "account takeover"}, headers=AUTH)
    assert r.status_code in (200, 503)
    if r.status_code == 200:
        assert r.json()["results"] == []
