"""Fix cycle 1 re-review (T41c) follow-ups: N1 shared lock registry, N2 bounded investigation queue,
N4 unused LLM providers are closed. Offline; fakes only."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from fraudintel.agent.service import InvestigationService
from fraudintel.domain.transaction import Transaction
from fraudintel.llm import factory
from fraudintel.llm.ollama import OllamaLLM
from tests.api.conftest import API, AUTH, Fakes

TXN = "TXN-00000001"


def test_n2_start_rejected_with_503_when_queue_full(
    client: TestClient,
    fakes: Fakes,
    ingested_transactions: list[Transaction],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fraudintel.api.routes import investigations as inv_routes

    monkeypatch.setattr(inv_routes, "MAX_QUEUED_INVESTIGATIONS", 0)
    r = client.post(f"{API}/investigations", json={"transaction_id": TXN}, headers=AUTH)
    assert r.status_code == 503
    assert r.json()["code"] == "too_many_investigations"
    assert fakes.service.run_calls == []
    # Rejected before create(): no RUNNING record is left behind.
    listed = client.get(f"{API}/investigations", headers=AUTH).json()
    assert listed["total"] == 0


def test_n2_start_allowed_below_cap(
    client: TestClient, fakes: Fakes, ingested_transactions: list[Transaction]
) -> None:
    r = client.post(f"{API}/investigations", json={"transaction_id": TXN}, headers=AUTH)
    assert r.status_code == 202


def test_n1_lock_registry_shared_across_service_instances(tmp_settings: Any) -> None:
    a = object.__new__(InvestigationService)
    b = object.__new__(InvestigationService)
    # Simulate __init__'s registry wiring without building graphs.
    for svc in (a, b):
        svc._create_lock = InvestigationService._shared_create_lock
        svc._locks = InvestigationService._shared_locks
        svc._locks_guard = InvestigationService._shared_locks_guard
    lock_a = a._lock_for("INV-0123456789ab")
    lock_b = b._lock_for("INV-0123456789ab")
    assert lock_a is lock_b
    assert a._create_lock is b._create_lock


def test_n1_real_init_uses_shared_registry() -> None:
    import inspect

    src = inspect.getsource(InvestigationService.__init__)
    assert "_shared_locks" in src and "_shared_create_lock" in src


def test_n4_auto_factory_closes_probed_provider_when_down(
    override_settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[int] = []
    monkeypatch.setattr(OllamaLLM, "is_available", lambda self: False)
    orig_close = OllamaLLM.close

    def spy(self: OllamaLLM) -> None:
        closed.append(id(self))
        orig_close(self)

    monkeypatch.setattr(OllamaLLM, "close", spy)
    settings = override_settings(llm_provider="auto", llm_probe_ttl_s=0)
    factory.get_llm(settings)
    assert len(closed) == 1
