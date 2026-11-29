"""B6 / Security L-03: the UI never sends the API key in clear text over a network or via an ambient proxy."""

from __future__ import annotations

from typing import Any

import pytest

from ui import api_client as api

KEY = "test-key-not-a-secret-0123456789"


@pytest.mark.parametrize(
    "base_url",
    [
        "http://127.0.0.1:8000/api/v1",
        "http://127.10.20.30:8000/api/v1",
        "http://localhost:8000/api/v1",
        "http://LOCALHOST./api/v1",
        "http://[::1]:8000/api/v1",
        "https://fraud-api.example.com/api/v1",
        "https://10.0.0.5/api/v1",
    ],
)
def test_key_allowed_for_loopback_http_and_any_https(base_url: str) -> None:
    assert api.insecure_key_target(base_url) is None
    assert api.ApiClient(base_url, KEY).key_transport_problem is None


@pytest.mark.parametrize(
    ("base_url", "fragment"),
    [
        ("http://10.0.0.5:8000/api/v1", "plain http to a non-local host (10.0.0.5)"),
        ("http://fraud-api.example.com/api/v1", "plain http to a non-local host"),
        ("http://localhost.evil.example/api/v1", "plain http to a non-local host"),
        ("http://0.0.0.0:8000/api/v1", "plain http to a non-local host"),
        ("ftp://127.0.0.1/api/v1", "is not http or https"),
        ("not a url", "is not http or https"),
    ],
)
def test_key_refused_for_cleartext_network_or_odd_schemes(base_url: str, fragment: str) -> None:
    problem = api.insecure_key_target(base_url)
    assert problem is not None and fragment in problem


def test_authenticated_call_refused_before_any_network_io(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_network(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("an HTTP client must not be created when the key would be sent insecurely")

    monkeypatch.setattr(api.ApiClient, "_http", no_network)
    client = api.ApiClient("http://192.168.1.20:8000/api/v1", KEY)
    with pytest.raises(api.ApiError) as info:
        client.list_transactions()
    err = info.value
    assert err.insecure and not err.unreachable and err.status_code is None
    assert err.code == api.INSECURE_TRANSPORT_CODE
    assert "Refusing to send the API key" in err.message and "FRAUDINTEL_API_BASE_URL" in err.message
    assert KEY not in err.message


def test_no_key_configured_means_nothing_to_protect(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a key there is no secret to leak: the request proceeds (the API then answers 401)."""
    calls: list[str] = []

    class _Boom:
        def __enter__(self) -> _Boom:
            calls.append("http")
            raise api.httpx.ConnectError("offline test")

        def __exit__(self, *_a: Any) -> None:
            return None

    monkeypatch.setattr(api.ApiClient, "_http", lambda self, timeout=None: _Boom())
    with pytest.raises(api.ApiError) as info:
        api.ApiClient("http://192.168.1.20:8000/api/v1", None).list_transactions()
    assert calls == ["http"] and info.value.unreachable and not info.value.insecure


def test_http_client_ignores_proxy_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.invalid:3128")
    with api.ApiClient("http://127.0.0.1:8000/api/v1", KEY)._http() as http:
        assert http.trust_env is False
        assert not any(t is not None for t in http._mounts.values())  # no proxy transports mounted
