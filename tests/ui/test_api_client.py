"""Unit tests for ui.api_client against an httpx.MockTransport fake (offline)."""

from __future__ import annotations

import logging

import pytest

from tests.ui import fake_api as fk
from ui import api_client as api


@pytest.fixture
def fake() -> fk.FakeApi:
    return fk.FakeApi()


def test_api_key_sent_only_in_header_never_in_url(fake: fk.FakeApi) -> None:
    client = fake.client()
    client.list_transactions(flagged=True, risk_band="high", limit=10)
    client.search_policies("account takeover", k=3)
    for req in fake.requests:
        assert fk.TEST_KEY not in str(req.url)
        assert req.headers["X-API-Key"] == fk.TEST_KEY
    assert fake.requests[0].url.params["flagged"] == "true"
    assert fake.requests[0].url.params["risk_band"] == "high"


def test_health_does_not_send_key(fake: fk.FakeApi) -> None:
    health = fake.client().health()
    assert health["status"] == "ok"
    assert "X-API-Key" not in fake.requests[-1].headers


def test_repr_hides_key(fake: fk.FakeApi) -> None:
    client = fake.client()
    assert fk.TEST_KEY not in repr(client)
    assert "api_key_configured=True" in repr(client)


def test_none_params_are_dropped_and_limit_clamped(fake: fk.FakeApi) -> None:
    fake.client().list_transactions(limit=10_000, offset=-5)
    params = fake.requests[-1].url.params
    assert "flagged" not in params and "risk_band" not in params
    assert params["limit"] == "500" and params["offset"] == "0"


def test_connection_refused_is_friendly(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    client = fk.FakeApi(down=True).client()
    with pytest.raises(api.ApiError) as info:
        client.list_transactions()
    assert info.value.unreachable
    assert "Cannot reach" in info.value.message and "run_api.sh" in info.value.message
    assert fk.TEST_KEY not in info.value.message
    assert fk.TEST_KEY not in caplog.text


@pytest.mark.parametrize(
    ("api_key", "status", "fragment"),
    [(None, 401, "not configured with an API key"), ("wrong-key", 403, "rejected the UI's API key")],
)
def test_auth_errors(fake: fk.FakeApi, api_key: str | None, status: int, fragment: str) -> None:
    with pytest.raises(api.ApiError) as info:
        fake.client(api_key).list_transactions()
    assert info.value.status_code == status
    assert fragment in info.value.message
    assert "wrong-key" not in info.value.message


def test_503_marked_unavailable() -> None:
    client = fk.FakeApi(empty=True).client()
    with pytest.raises(api.ApiError) as info:
        client.model_metrics()
    assert info.value.unavailable
    assert "No trained model" in info.value.message


def test_500_message_is_generic() -> None:
    fake = fk.FakeApi(
        fail={"/transactions": (500, {"detail": "Internal server error", "code": "internal_error"})}
    )
    with pytest.raises(api.ApiError) as info:
        fake.client().list_transactions()
    assert "internal error" in info.value.message


def test_422_formats_validation_detail(fake: fk.FakeApi) -> None:
    fake.fail["/policies/search"] = (
        422,
        {"detail": [{"loc": ["query", "q"], "msg": "too short"}], "code": "validation_error"},
    )
    with pytest.raises(api.ApiError) as info:
        fake.client().search_policies("abc")
    assert info.value.message == "Invalid request: q: too short"


def test_get_transaction_and_404(fake: fk.FakeApi) -> None:
    client = fake.client()
    detail = client.get_transaction(fk.TXN_ID)
    assert detail["score"]["probability"] == pytest.approx(0.93)
    with pytest.raises(api.ApiError) as info:
        client.get_transaction("TXN-99999999")
    assert info.value.status_code == 404


@pytest.mark.parametrize("bad", ["", "TXN-1", "TXN-00000001/../x", "txn-00000001?x=1"])
def test_invalid_ids_rejected_before_request(fake: fk.FakeApi, bad: str) -> None:
    with pytest.raises(api.ApiError):
        fake.client().get_transaction(bad)
    with pytest.raises(api.ApiError):
        fake.client().get_investigation(bad)
    assert fake.requests == []


def test_start_investigation_created() -> None:
    fake = fk.FakeApi(empty=True)
    result = fake.client().start_investigation(fk.TXN_ID)
    assert result["created"] is True
    assert result["investigation"]["status"] == "running"


def test_start_investigation_409_returns_existing(fake: fk.FakeApi) -> None:
    result = fake.client().start_investigation(fk.TXN_ID)
    assert result["created"] is False
    assert result["investigation"]["investigation_id"] == fk.INV_AWAITING


def test_decide_approve_and_body(fake: fk.FakeApi) -> None:
    inv = fake.client().decide(fk.INV_AWAITING, decision="approve", analyst=" j.doe ", notes="ok")
    assert inv["status"] == "completed"
    import json

    body = json.loads(fake.requests[-1].content)
    assert body == {"decision": "approve", "analyst": "j.doe", "notes": "ok"}


def test_decide_override_sends_final_action(fake: fk.FakeApi) -> None:
    inv = fake.client().decide(
        fk.INV_AWAITING, decision="override", analyst="a", notes="", final_action="monitor"
    )
    assert inv["final_action"] == "monitor"


@pytest.mark.parametrize(
    ("kwargs", "fragment"),
    [
        ({"decision": "reject", "analyst": "a", "notes": "no"}, "at least 5"),
        ({"decision": "override", "analyst": "a"}, "final action"),
        ({"decision": "approve", "analyst": "a", "final_action": "monitor"}, "only be chosen"),
        ({"decision": "approve", "analyst": ""}, "Analyst name"),
        ({"decision": "approve", "analyst": "<script>"}, "Analyst name"),
        ({"decision": "maybe", "analyst": "a"}, "Unknown decision"),
    ],
)
def test_decide_client_validation(fake: fk.FakeApi, kwargs: dict, fragment: str) -> None:
    with pytest.raises(api.ApiError) as info:
        fake.client().decide(fk.INV_AWAITING, **kwargs)
    assert fragment in info.value.message
    assert fake.requests == []


def test_decide_conflict(fake: fk.FakeApi) -> None:
    with pytest.raises(api.ApiError) as info:
        fake.client().decide(fk.INV_COMPLETED, decision="approve", analyst="a")
    assert info.value.status_code == 409


def test_report_markdown(fake: fk.FakeApi) -> None:
    text = fake.client().get_report(fk.INV_COMPLETED)
    assert text.startswith("# Investigation report")
    assert fake.requests[-1].url.params["inline"] == "true"


def test_policy_search_validates_length(fake: fk.FakeApi) -> None:
    client = fake.client()
    with pytest.raises(api.ApiError):
        client.search_policies("ab")
    with pytest.raises(api.ApiError):
        client.search_policies("x" * 501)
    assert fake.requests == []
    res = client.search_policies("  account takeover  ", k=50)
    assert res["results"][0]["source"] == "account_takeover_policy.md"
    assert fake.requests[-1].url.params["k"] == "10"
    assert fake.requests[-1].url.params["q"] == "account takeover"


def test_misc_endpoints(fake: fk.FakeApi) -> None:
    client = fake.client()
    assert client.model_versions()["current"] == "v2"
    assert client.model_metrics("v1")["model_version"] == "v1"
    assert client.list_policies()[0]["n_chunks"] == 6
    assert client.list_investigations(status="awaiting_approval")["total"] == 1
    assert client.audit(fk.INV_COMPLETED)[0]["event"] == "investigation_started"
    assert client.score_transaction(fk.TXN_ID)["model_version"] == "v2"
    with pytest.raises(api.ApiError):
        client.model_metrics("latest; drop")
    with pytest.raises(api.ApiError):
        client.list_investigations(status="bogus")


def test_get_client_reads_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from fraudintel.config import get_settings

    monkeypatch.setenv("FRAUDINTEL_API_KEY", "from-env-key")
    monkeypatch.setenv("FRAUDINTEL_API_BASE_URL", "http://127.0.0.1:9999/api/v1/")
    get_settings.cache_clear()
    try:
        client = api.get_client()
        assert client.base_url == "http://127.0.0.1:9999/api/v1"
        assert client.has_api_key
        assert "from-env-key" not in repr(client)
    finally:
        get_settings.cache_clear()
