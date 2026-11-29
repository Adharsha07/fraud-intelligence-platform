"""AC10: API key on every endpoint except /health and docs; startup refusal; logging; middleware; errors."""

from __future__ import annotations

import logging
from collections.abc import Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fraudintel.api import deps
from fraudintel.api.main import MAX_BODY_BYTES, create_app
from fraudintel.config import Settings
from fraudintel.domain.investigation import Investigation, InvestigationStatus
from fraudintel.domain.transaction import Transaction
from fraudintel.errors import ConfigurationError
from fraudintel.storage.investigations_repo import InvestigationsRepo
from tests.api.conftest import API, AUTH

PUBLIC_PATHS = {f"{API}/health", "/docs", "/openapi.json", "/docs/oauth2-redirect"}

# Concrete, syntactically valid values for every path parameter.
_PATH_VALUES = {"{transaction_id}": "TXN-00000001", "{investigation_id}": "INV-0123456789ab"}


def _protected_routes(app: FastAPI) -> list[tuple[str, str]]:
    """Every (method, concrete path) in the OpenAPI schema except the public ones.

    Uses the schema rather than ``app.routes`` because newer FastAPI versions nest included routers."""
    out: list[tuple[str, str]] = []
    for raw_path, operations in app.openapi()["paths"].items():
        if raw_path in PUBLIC_PATHS:
            continue
        path = raw_path
        for placeholder, value in _PATH_VALUES.items():
            path = path.replace(placeholder, value)
        for method in operations:
            out.append((method.upper(), path))
    return out


def test_openapi_marks_key_security(app: FastAPI) -> None:
    schema = app.openapi()
    assert "APIKeyHeader" in schema["components"]["securitySchemes"]
    assert "security" not in schema["paths"][f"{API}/health"]["get"]
    assert schema["paths"][f"{API}/audit"]["get"]["security"] == [{"APIKeyHeader": []}]


EXPECTED_ROUTES = {
    ("POST", f"{API}/transactions/ingest"),
    ("GET", f"{API}/transactions"),
    ("GET", f"{API}/transactions/TXN-00000001"),
    ("POST", f"{API}/transactions/TXN-00000001/score"),
    ("POST", f"{API}/score"),
    ("GET", f"{API}/model/metrics"),
    ("GET", f"{API}/model/versions"),
    ("GET", f"{API}/policies"),
    ("GET", f"{API}/policies/search"),
    ("POST", f"{API}/investigations"),
    ("GET", f"{API}/investigations"),
    ("GET", f"{API}/investigations/INV-0123456789ab"),
    ("POST", f"{API}/investigations/INV-0123456789ab/decision"),
    ("GET", f"{API}/investigations/INV-0123456789ab/report"),
    ("GET", f"{API}/audit"),
}


def test_route_table_matches_contract(app: FastAPI) -> None:
    assert set(_protected_routes(app)) == EXPECTED_ROUTES


def test_every_protected_route_requires_key(client: TestClient, app: FastAPI) -> None:
    routes = _protected_routes(app)
    assert len(routes) == len(EXPECTED_ROUTES)
    for method, path in routes:
        missing = client.request(method, path)
        assert missing.status_code == 401, (method, path, missing.text)
        assert missing.json()["code"] == "missing_api_key"
        assert missing.headers.get("www-authenticate") == "APIKey"

        wrong = client.request(method, path, headers={"X-API-Key": "nope-wrong-key"})
        assert wrong.status_code == 403, (method, path, wrong.text)
        assert wrong.json() == {"detail": "Invalid API key", "code": "invalid_api_key"}

        blank = client.request(method, path, headers={"X-API-Key": ""})
        assert blank.status_code == 401, (method, path)


def test_auth_checked_before_validation(client: TestClient) -> None:
    # An invalid body without a key must not leak validation details: 401, not 422.
    r = client.post(f"{API}/investigations", json={"transaction_id": "bad"})
    assert r.status_code == 401
    r = client.post(f"{API}/investigations", json={"transaction_id": "bad"}, headers=AUTH)
    assert r.status_code == 422


def test_key_comparison_is_exact(client: TestClient) -> None:
    for candidate in ("test-ke", "test-key ", "TEST-KEY", "test-keyx"):
        r = client.get(f"{API}/audit", headers={"X-API-Key": candidate})
        assert r.status_code in (401, 403), candidate
    assert client.get(f"{API}/audit", headers=AUTH).status_code == 200


def test_health_and_docs_are_public(client: TestClient) -> None:
    r = client.get(f"{API}/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert set(body) == {"status", "version", "model_version", "llm", "embedder", "policy_index"}
    assert client.get("/openapi.json").status_code == 200
    assert client.get("/docs").status_code == 200


def test_health_degraded_without_ml_or_agent(raw_client: TestClient) -> None:
    """No overrides, no trained model: /health is still 200 with model_version null."""
    r = raw_client.get(f"{API}/health")
    assert r.status_code == 200
    body = r.json()
    assert body["model_version"] is None
    assert body["policy_index"] == {"chunks": 0, "embedder": None}
    assert isinstance(body["llm"]["available"], bool)
    # template / hashing providers are configured in tests -> no network needed
    assert "test-key" not in r.text


@pytest.mark.parametrize(
    ("method", "path", "json"),
    [
        ("POST", f"{API}/transactions/TXN-00000001/score", None),
        ("POST", f"{API}/investigations", {"transaction_id": "TXN-00000001"}),
    ],
)
def test_ml_dependent_endpoints_503_when_model_missing(
    raw_client: TestClient, ingested_transactions: list[Transaction], method: str, path: str, json: object
) -> None:
    r = raw_client.request(method, path, json=json, headers=AUTH)
    assert r.status_code == 503, r.text
    assert r.json()["code"] in {"model_not_trained", "component_unavailable"}


# ----------------------------------------------------------------------------- startup


def test_app_refuses_to_start_without_key(override_settings: Callable[..., Settings]) -> None:
    settings = override_settings(api_key="")
    assert settings.api_key_value is None
    with (
        pytest.raises(ConfigurationError, match="FRAUDINTEL_API_KEY is not set"),
        TestClient(create_app(settings)),
    ):
        pass


@pytest.mark.parametrize("placeholder", ["change-me", "CHANGE-ME", "changeme"])
def test_app_refuses_placeholder_key(override_settings: Callable[..., Settings], placeholder: str) -> None:
    settings = override_settings(api_key=placeholder)
    with pytest.raises(ConfigurationError, match="placeholder"), TestClient(create_app(settings)):
        pass


def test_create_app_without_settings_resolves_at_startup(tmp_settings: Settings) -> None:
    app = create_app()  # get_settings() -> isolated test env
    with TestClient(app) as c:
        assert c.get(f"{API}/health").status_code == 200
        assert c.get(f"{API}/audit", headers=AUTH).status_code == 200


def test_running_investigations_marked_failed_on_startup(
    tmp_settings: Settings, inv_repo: InvestigationsRepo, ingested_transactions: list[Transaction]
) -> None:
    stale = Investigation(
        investigation_id="INV-aaaaaaaaaaaa",
        transaction_id=ingested_transactions[0].transaction_id,
        status=InvestigationStatus.RUNNING,
    )
    inv_repo.save(stale)
    with TestClient(create_app(tmp_settings)) as c:
        body = c.get(f"{API}/investigations/{stale.investigation_id}", headers=AUTH).json()
        assert body["status"] == "failed"
        assert body["error"] == "interrupted by restart"
        events = [e["event"] for e in c.get(f"{API}/audit", headers=AUTH).json()["items"]]
        assert "investigation_failed" in events


# ----------------------------------------------------------------------------- logging / secrets


def test_api_key_never_logged(
    wired_app: FastAPI, override_settings: Callable[..., Settings], caplog: pytest.LogCaptureFixture
) -> None:
    secret = "sup3r-s3cret-key-value-0123456789"
    settings = override_settings(api_key=secret)
    app = create_app(settings)
    app.dependency_overrides.update(wired_app.dependency_overrides)
    caplog.set_level(logging.DEBUG)
    with TestClient(app) as c:
        assert c.get(f"{API}/audit", headers={"X-API-Key": secret}).status_code == 200
        assert c.get(f"{API}/audit", headers={"X-API-Key": secret + "x"}).status_code == 403
        assert c.get(f"{API}/transactions/TXN-00000001", headers={"X-API-Key": secret}).status_code == 404
    assert caplog.records, "expected request logs"
    for record in caplog.records:
        assert secret not in record.getMessage()
        assert secret not in str(record.__dict__)


def test_request_id_echoed_or_generated(client: TestClient) -> None:
    r = client.get(f"{API}/health", headers={"X-Request-ID": "abc-123"})
    assert r.headers["x-request-id"] == "abc-123"
    r = client.get(f"{API}/health", headers={"X-Request-ID": "bad id\twith junk"})
    assert r.headers["x-request-id"] != "bad id\twith junk"
    assert len(r.headers["x-request-id"]) == 32


def test_no_cors_headers(client: TestClient) -> None:
    r = client.get(f"{API}/health", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in r.headers


# ----------------------------------------------------------------------------- body size / errors


def test_body_over_cap_rejected_by_content_length(client: TestClient) -> None:
    r = client.post(
        f"{API}/transactions/ingest",
        content=b"x" * (MAX_BODY_BYTES + 1),
        headers={**AUTH, "content-type": "application/json"},
    )
    assert r.status_code == 413
    assert r.json() == {"detail": "Request body too large", "code": "payload_too_large"}


def test_chunked_body_over_cap_rejected(client: TestClient) -> None:
    def chunks():  # no Content-Length -> chunked transfer
        for _ in range(MAX_BODY_BYTES // (1024 * 1024) + 2):
            yield b"x" * (1024 * 1024)

    r = client.post(
        f"{API}/transactions/ingest", content=chunks(), headers={**AUTH, "content-type": "application/json"}
    )
    assert r.status_code == 413


def test_chunked_body_under_cap_is_replayed(client: TestClient) -> None:
    def chunks():
        yield b'{"records": [{"transaction_id": '
        yield b'"TXN-00000001"}]}'

    r = client.post(
        f"{API}/transactions/ingest", content=chunks(), headers={**AUTH, "content-type": "application/json"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["accepted"] == 1


def test_unhandled_error_is_generic_500(wired_app: FastAPI) -> None:
    class Boom:
        def score_by_id(self, *_a: object, **_k: object) -> None:
            raise RuntimeError("internal detail /etc/secret path")

    wired_app.dependency_overrides[deps.get_scorer] = lambda: Boom()
    with TestClient(wired_app, raise_server_exceptions=False) as c:
        r = c.post(f"{API}/transactions/TXN-00000001/score", headers=AUTH)
    assert r.status_code == 500
    assert r.json() == {"detail": "Internal server error", "code": "internal_error"}
    assert "secret" not in r.text and "Traceback" not in r.text


def test_validation_error_does_not_echo_input(client: TestClient) -> None:
    r = client.post(f"{API}/investigations", json={"transaction_id": "SENSITIVE-VALUE-123"}, headers=AUTH)
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "validation_error"
    assert isinstance(body["detail"], list) and body["detail"]
    assert "SENSITIVE-VALUE-123" not in r.text


def test_unknown_route_404_shape(client: TestClient) -> None:
    r = client.get(f"{API}/nope", headers=AUTH)
    assert r.status_code == 404
    assert r.json()["code"] == "not_found"
