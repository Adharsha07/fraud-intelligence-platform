"""In-memory fake of the REST API served through ``httpx.MockTransport`` (offline UI tests)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import httpx
from ui.api_client import ApiClient

BASE_URL = "http://fake-api.local/api/v1"
TEST_KEY = "ui-test-key-not-a-secret"

TXN_ID = "TXN-00000042"
INV_AWAITING = "INV-0123456789ab"
INV_COMPLETED = "INV-ba9876543210"
INV_RUNNING = "INV-aaaaaaaaaaaa"

TXN = {
    "transaction_id": TXN_ID,
    "customer_id": "CUST-000123",
    "merchant_id": "MER-00042",
    "merchant_category": "electronics",
    "amount": "4999.99",
    "currency": "USD",
    "timestamp": "2026-03-01T12:30:00Z",
    "channel": "ecommerce",
    "device_id": "DEV-0a1b2c3d",
    "country": "RO",
    "latitude": 44.43,
    "longitude": 26.1,
}

SCORE = {
    "transaction_id": TXN_ID,
    "probability": 0.93,
    "risk_band": "high",
    "flagged": True,
    "model_version": "v2",
    "base_value": -3.2,
    "top_contributions": [
        {
            "feature": "amount_zscore",
            "value": 7.3,
            "contribution": 2.1,
            "description": "Amount is 7.3σ above mean",
        },
        {"feature": "is_new_device", "value": 1.0, "contribution": 1.2, "description": "New device"},
        {"feature": "is_new_country", "value": 1.0, "contribution": 0.8, "description": "New country"},
        {"feature": "hour_of_day", "value": 12.0, "contribution": -0.2, "description": "Daytime"},
    ],
    "features": {"amount_zscore": 7.3},
    "scored_at": "2026-03-01T12:31:00Z",
}

EVIDENCE = {
    "chunk_id": "account_takeover_policy#detection-indicators-0",
    "source": "account_takeover_policy.md",
    "title": "Account Takeover Policy",
    "section": "Detection indicators",
    "text": "New device plus new country within 24h. ![x](http://evil.example/p.png) Costs $5 and $10.",
    "score": 0.81,
    "retrieval_mode": "lexical",
}

RECOMMENDATION = {
    "action": "block_card_and_contact_customer",
    "rationale": "High score with account-takeover indicators.",
    "suspected_patterns": ["account_takeover"],
    "cited_chunk_ids": [EVIDENCE["chunk_id"]],
}


def _inv(inv_id: str, status: str, **extra: Any) -> dict[str, Any]:
    base = {
        "investigation_id": inv_id,
        "transaction_id": TXN_ID,
        "status": status,
        "score": SCORE,
        "history_summary": {"n_prior": 12},
        "evidence": [EVIDENCE],
        "narrative": "The customer <script>alert(1)</script> used a **new device**.",
        "narrative_source": "template",
        "recommendation": RECOMMENDATION,
        "decision": None,
        "final_action": None,
        "report_path": None,
        "error": None,
        "created_at": "2026-03-01T12:40:00Z",
        "updated_at": "2026-03-01T12:41:00Z",
    }
    base.update(extra)
    return base


METRICS = {
    "model_version": "v2",
    "backend": "sklearn",
    "trained_at": "2026-03-01T10:00:00Z",
    "n_train": 16000,
    "n_test": 4000,
    "fraud_rate_train": 0.03,
    "fraud_rate_test": 0.03,
    "roc_auc": 0.95,
    "pr_auc": 0.71,
    "threshold": 0.3,
    "precision": 0.62,
    "recall": 0.78,
    "f1": 0.69,
    "confusion_matrix": [[3800, 80], [26, 94]],
    "feature_importance": {"amount_zscore": 0.9, "is_new_device": 0.4},
    "data_seed": 42,
}

REPORT_MD = "# Investigation report\n\nDecision: **approve**. Amount $4,999.99.\n"


@dataclass
class FakeApi:
    """Configurable fake. ``fail`` maps a path prefix to (status, body) to simulate errors;
    ``down=True`` simulates a refused connection."""

    down: bool = False
    empty: bool = False
    advance_running: bool = False
    """If True, a running investigation becomes awaiting_approval when it is next fetched."""
    fail: dict[str, tuple[int, dict[str, Any]]] = field(default_factory=dict)
    requests: list[httpx.Request] = field(default_factory=list)
    investigations: dict[str, dict[str, Any]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.investigations and not self.empty:
            completed = _inv(
                INV_COMPLETED,
                "completed",
                decision={
                    "decision": "approve",
                    "analyst": "j.doe",
                    "notes": "Confirmed with customer",
                    "final_action": None,
                    "decided_at": "2026-03-01T13:00:00Z",
                },
                final_action="block_card_and_contact_customer",
                report_path=f"reports/generated/{INV_COMPLETED}.md",
            )
            self.investigations = {
                INV_AWAITING: _inv(INV_AWAITING, "awaiting_approval"),
                INV_COMPLETED: completed,
            }

    # -- transport ---------------------------------------------------------------------------
    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        path = request.url.path.removeprefix("/api/v1")
        for prefix, (status, body) in self.fail.items():
            if path.startswith(prefix):
                return httpx.Response(status, json=body)
        if path != "/health" and request.headers.get("X-API-Key") != TEST_KEY:
            if "X-API-Key" not in request.headers:
                return httpx.Response(401, json={"detail": "Missing API key", "code": "missing_api_key"})
            return httpx.Response(403, json={"detail": "Invalid API key", "code": "invalid_api_key"})
        return self._route(request, path)

    def client(self, api_key: str | None = TEST_KEY) -> ApiClient:
        return ApiClient(BASE_URL, api_key, transport=httpx.MockTransport(self.handler))

    # -- routes ------------------------------------------------------------------------------
    def _route(self, request: httpx.Request, path: str) -> httpx.Response:
        method = request.method
        params = request.url.params
        if path == "/health":
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "version": "0.1.0",
                    "model_version": None if self.empty else "v2",
                    "llm": {"provider": "template", "available": True},
                    "embedder": {"name": "hashing", "available": True},
                    "policy_index": {"chunks": 0 if self.empty else 42, "embedder": "hashing"},
                },
            )
        if path == "/transactions" and method == "GET":
            items = [] if self.empty else [{**TXN, "probability": 0.93, "risk_band": "high", "flagged": True}]
            if params.get("risk_band") == "medium":
                items = []
            limit = int(params.get("limit", 50))
            return httpx.Response(
                200,
                json={
                    "items": items[:limit],
                    "total": len(items),
                    "limit": limit,
                    "offset": int(params.get("offset", 0)),
                },
            )
        if path == f"/transactions/{TXN_ID}" and method == "GET":
            return httpx.Response(
                200,
                json={
                    "transaction": TXN,
                    "score": SCORE,
                    "history": {
                        "n_prior": 12,
                        "last_30d_count": 3,
                        "avg_amount": 54.2,
                        "countries": ["US"],
                        "devices": ["DEV-11111111"],
                        "last_txn_at": "2026-02-27T09:00:00Z",
                    },
                    "investigations": [
                        {
                            "investigation_id": i["investigation_id"],
                            "status": i["status"],
                            "updated_at": i["updated_at"],
                        }
                        for i in self.investigations.values()
                    ],
                },
            )
        if path.startswith("/transactions/") and path.endswith("/score") and method == "POST":
            return httpx.Response(200, json=SCORE)
        if path.startswith("/transactions/"):
            return httpx.Response(404, json={"detail": "Transaction not found", "code": "not_found"})
        if path == "/model/versions":
            if self.empty:
                return httpx.Response(200, json={"current": None, "versions": []})
            return httpx.Response(
                200, json={"current": "v2", "versions": [{**METRICS, "model_version": "v1"}, METRICS]}
            )
        if path == "/model/metrics":
            if self.empty:
                return httpx.Response(
                    503, json={"detail": "No trained model is available.", "code": "model_not_trained"}
                )
            return httpx.Response(200, json={**METRICS, "model_version": params.get("version", "v2")})
        if path == "/policies":
            docs = (
                []
                if self.empty
                else [
                    {
                        "source": "account_takeover_policy.md",
                        "title": "Account Takeover Policy",
                        "n_chunks": 6,
                    }
                ]
            )
            return httpx.Response(200, json={"documents": docs})
        if path == "/policies/search":
            q = params.get("q", "")
            if not 3 <= len(q) <= 500:
                return httpx.Response(
                    422,
                    json={
                        "detail": [{"loc": ["query", "q"], "msg": "bad length"}],
                        "code": "validation_error",
                    },
                )
            results = [] if self.empty else [EVIDENCE]
            return httpx.Response(
                200, json={"query": q, "results": results, "retrieval_mode": "lexical" if results else None}
            )
        if path == "/investigations" and method == "POST":
            body = json.loads(request.content)
            active = [
                i for i in self.investigations.values() if i["status"] in ("running", "awaiting_approval")
            ]
            if active:
                existing = active[0]["investigation_id"]
                return httpx.Response(
                    409,
                    json={
                        "detail": f"An active investigation already exists: {existing}",
                        "code": "conflict",
                        "investigation_id": existing,
                    },
                )
            inv = _inv(INV_RUNNING, "running", transaction_id=body["transaction_id"])
            self.investigations[INV_RUNNING] = inv
            return httpx.Response(202, json=inv)
        if path == "/investigations" and method == "GET":
            status = params.get("status")
            items = [i for i in self.investigations.values() if status is None or i["status"] == status]
            return httpx.Response(200, json={"items": items, "total": len(items), "limit": 50, "offset": 0})
        if path.startswith("/investigations/"):
            parts = path.split("/")
            inv = self.investigations.get(parts[2])
            if inv is None:
                return httpx.Response(404, json={"detail": "Investigation not found", "code": "not_found"})
            if len(parts) == 3:
                if self.advance_running and inv["status"] == "running":
                    inv["status"] = "awaiting_approval"
                return httpx.Response(200, json=inv)
            if parts[3] == "decision" and method == "POST":
                if inv["status"] != "awaiting_approval":
                    return httpx.Response(409, json={"detail": "Not awaiting approval", "code": "conflict"})
                body = json.loads(request.content)
                inv.update(status="completed", decision={**body, "decided_at": "2026-03-01T13:00:00Z"})
                inv["final_action"] = body.get("final_action") or (
                    "clear" if body["decision"] == "reject" else RECOMMENDATION["action"]
                )
                return httpx.Response(200, json=inv)
            if parts[3] == "report":
                if inv["status"] != "completed":
                    return httpx.Response(404, json={"detail": "Report not available", "code": "not_found"})
                return httpx.Response(
                    200, text=REPORT_MD, headers={"Content-Type": "text/markdown; charset=utf-8"}
                )
        if path == "/audit":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": 1,
                            "investigation_id": params.get("investigation_id") or INV_COMPLETED,
                            "transaction_id": TXN_ID,
                            "event": "investigation_started",
                            "actor": "system",
                            "details": {},
                            "created_at": "2026-03-01T12:40:00Z",
                        }
                    ]
                },
            )
        return httpx.Response(404, json={"detail": "no route", "code": "not_found"})
