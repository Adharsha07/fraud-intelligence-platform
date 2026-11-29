"""Unit tests for ``ServiceContainer`` lifecycle fixes and the background-job concurrency cap.

Every lazily-imported component (scorer, retriever, LLM factory, InvestigationService, SqliteSaver) is
replaced by a fake through ``deps._load``, so nothing from ml / rag / agent / langgraph is exercised.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient

from fraudintel.api import deps
from fraudintel.api.deps import InFlightJobs, NullRetriever, ServiceContainer
from fraudintel.api.errors import ComponentUnavailableError
from fraudintel.api.main import MAX_BODY_BYTES, SECURITY_HEADERS
from fraudintel.api.routes import investigations as inv_routes
from fraudintel.config import Settings
from fraudintel.storage.db import Database
from fraudintel.storage.investigations_repo import InvestigationsRepo
from tests.api.conftest import API, AUTH, FakeRegistry

# ----------------------------------------------------------------------------- fakes


class FakeService:
    def __init__(self, settings: Any, scorer: Any, retriever: Any, llm: Any, *rest: Any) -> None:
        self.scorer, self.retriever, self.llm = scorer, retriever, llm
        self.checkpointer = rest[-1]


class FakeSaver:
    instances: ClassVar[list[FakeSaver]] = []

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        FakeSaver.instances.append(self)


class FakeLLM:
    def __init__(self, name: str) -> None:
        self.name = name


class BrokenSaver:
    def __init__(self, conn: sqlite3.Connection) -> None:
        raise RuntimeError("saver setup failed")


class FakeScorerCls:
    instances: int = 0

    def __init__(self, *_a: Any) -> None:
        FakeScorerCls.instances += 1
        self.reload_calls = 0
        self.reload_error: Exception | None = None

    def reload(self) -> None:
        self.reload_calls += 1
        if self.reload_error is not None:
            raise self.reload_error


class Harness:
    """A container whose lazy components are fakes; knobs to flip index stamp / failures."""

    def __init__(self, container: ServiceContainer, monkeypatch: pytest.MonkeyPatch) -> None:
        self.c = container
        self.stamp: str | None = "idx-1"
        self.retriever_error: Exception | None = None
        self.retriever_builds = 0
        self.llm_error: Exception | None = None
        self.llm_name: str | None = None  # None -> a nameless object (stable key)
        self.saver_cls: type = FakeSaver
        self.scorer_cls: type = FakeScorerCls
        self.connections: list[sqlite3.Connection] = []
        self.registry = FakeRegistry(current="v1")
        FakeSaver.instances = []
        FakeScorerCls.instances = 0

        def fake_load(module: str, attr: str, component: str) -> Any:
            table = {
                "InvestigationService": FakeService,
                "SqliteSaver": self.saver_cls,
                "get_llm": self._get_llm,
                "FraudScorer": self.scorer_cls,
            }
            return table[attr]

        real_connect = sqlite3.connect

        def tracking_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
            conn = real_connect(*args, **kwargs)
            self.connections.append(conn)
            return conn

        monkeypatch.setattr(deps, "_load", fake_load)
        monkeypatch.setattr(deps.sqlite3, "connect", tracking_connect)
        monkeypatch.setattr(container, "_index_stamp", lambda: self.stamp)
        monkeypatch.setattr(container, "_build_retriever", self._build_retriever)
        monkeypatch.setattr(container, "registry", lambda: self.registry)

    def _get_llm(self, settings: Settings) -> Any:
        if self.llm_error is not None:
            raise self.llm_error
        if self.llm_name is None:
            return object()
        return FakeLLM(self.llm_name)

    def _build_retriever(self) -> Any:
        self.retriever_builds += 1
        if self.retriever_error is not None:
            raise self.retriever_error
        return object()


def _is_closed(conn: sqlite3.Connection) -> bool:
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False


@pytest.fixture
def harness(tmp_settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> Harness:
    return Harness(ServiceContainer(tmp_settings, db), monkeypatch)


# ----------------------------------------------------------------------------- R2: retriever refresh


def test_service_rebuilt_when_policy_index_changes(harness: Harness) -> None:
    c = harness.c
    first = c.investigation_service()
    assert c.investigation_service() is first  # cached while the index is unchanged
    assert harness.retriever_builds == 1

    harness.stamp = "idx-2"  # e.g. `cli index-policies` re-indexed while the API runs
    second = c.investigation_service()
    assert second is not first
    assert second.retriever is not first.retriever
    assert second.retriever is c.retriever()  # the service sees the current retriever
    # the checkpointer (and its single sqlite connection) is reused across rebuilds
    assert second.checkpointer is first.checkpointer
    assert len(harness.connections) == 1 and len(FakeSaver.instances) == 1
    c.close(drain_timeout_s=0.1)
    assert _is_closed(harness.connections[0])


def test_service_rebuilt_when_llm_selection_changes(harness: Harness) -> None:
    """R2 (LLM part): the API started while Ollama was down (template LLM); once ``get_llm`` selects
    Ollama the cached service is rebuilt with it. A fresh provider object with the same identity does
    not trigger a rebuild."""
    c = harness.c
    harness.llm_name = "template"
    first = c.investigation_service()
    assert c.investigation_service() is first  # same provider identity -> cached

    harness.llm_name = "ollama:llama3.2:3b"
    second = c.investigation_service()
    assert second is not first
    assert second.llm.name == "ollama:llama3.2:3b"
    assert second.retriever is first.retriever
    assert second.checkpointer is first.checkpointer
    assert len(harness.connections) == 1
    assert c.investigation_service() is second
    c.close(drain_timeout_s=0.1)


# ----------------------------------------------------------------------------- R3: failures


def test_retriever_failure_falls_back_to_null_retriever(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="fraudintel.api.deps")
    harness.retriever_error = RuntimeError("embedding index corrupt")
    c = harness.c
    service = c.investigation_service()  # no 503: retrieval never fails an investigation
    assert isinstance(service.retriever, NullRetriever)
    assert service.retriever.search("anything", k=4) == []
    assert "policy retriever unavailable" in caplog.text

    assert c.investigation_service() is service
    assert harness.retriever_builds == 1  # not retried while the index is unchanged

    # the index changes and the retriever can be built again -> the service picks it up
    harness.retriever_error = None
    harness.stamp = "idx-2"
    recovered = c.investigation_service()
    assert recovered is not service
    assert not isinstance(recovered.retriever, NullRetriever)
    assert recovered.checkpointer is service.checkpointer
    c.close(drain_timeout_s=0.1)


def test_retriever_failure_after_reindex_does_not_retry_each_request(harness: Harness) -> None:
    c = harness.c
    c.investigation_service()
    harness.stamp = "idx-2"
    harness.retriever_error = RuntimeError("boom")
    s1 = c.investigation_service()
    s2 = c.investigation_service()
    assert isinstance(s1.retriever, NullRetriever) and s2 is s1
    assert harness.retriever_builds == 2
    c.close(drain_timeout_s=0.1)


def test_checkpoint_connection_closed_when_saver_construction_fails(harness: Harness) -> None:
    harness.saver_cls = BrokenSaver
    with pytest.raises(RuntimeError, match="saver setup failed"):
        harness.c.investigation_service()
    assert len(harness.connections) == 1 and _is_closed(harness.connections[0])
    assert harness.c._checkpoint_conn is None

    harness.saver_cls = FakeSaver  # recovers on the next request
    assert harness.c.investigation_service().checkpointer is FakeSaver.instances[0]
    harness.c.close(drain_timeout_s=0.1)


def test_llm_failure_opens_no_checkpoint_connection(harness: Harness) -> None:
    harness.llm_error = RuntimeError("llm factory broke")
    for _ in range(2):
        with pytest.raises(RuntimeError, match="llm factory broke"):
            harness.c.investigation_service()
    assert harness.connections == []
    harness.llm_error = None
    harness.c.investigation_service()
    assert len(harness.connections) == 1
    harness.c.close(drain_timeout_s=0.1)


# ----------------------------------------------------------------------------- R9: scorer reload


def test_failed_reload_keeps_old_scorer_and_is_not_retried(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.ERROR, logger="fraudintel.api.deps")
    c = harness.c
    scorer = c.scorer()
    assert c._scorer_version == "v1"

    scorer.reload_error = RuntimeError("v2 artefact unreadable")
    harness.registry.current = "v2"
    for _ in range(3):
        assert c.scorer() is scorer  # old model keeps serving
    assert scorer.reload_calls == 1  # failed version not retried on every request
    assert c._scorer_version == "v1"
    assert "model load failed" in caplog.text

    scorer.reload_error = None
    harness.registry.current = "v3"  # a different version is promoted -> try again
    assert c.scorer() is scorer
    assert scorer.reload_calls == 2 and c._scorer_version == "v3"


def test_failed_initial_load_is_not_retried_until_version_changes(harness: Harness) -> None:
    class Broken(FakeScorerCls):
        def __init__(self, *_a: Any) -> None:
            super().__init__()
            raise RuntimeError("cannot load v1")

    harness.scorer_cls = Broken
    with pytest.raises(RuntimeError):
        harness.c.scorer()
    with pytest.raises(ComponentUnavailableError, match="v1 could not be loaded"):
        harness.c.scorer()
    assert FakeScorerCls.instances == 1

    harness.scorer_cls = FakeScorerCls
    harness.registry.current = "v2"
    assert harness.c.scorer() is not None
    assert FakeScorerCls.instances == 2


# ----------------------------------------------------------------------------- R10: close drains jobs


def test_close_waits_for_in_flight_jobs(harness: Harness) -> None:
    c = harness.c
    c.investigation_service()
    conn = harness.connections[0]
    finished: list[bool] = []
    started = threading.Event()

    def job() -> None:
        with c.jobs.track():
            started.set()
            time.sleep(0.3)
            finished.append(_is_closed(conn))  # the connection must still be open while running

    t = threading.Thread(target=job)
    t.start()
    started.wait(2)
    c.close(drain_timeout_s=5)
    t.join(2)
    assert finished == [False]
    assert _is_closed(conn)


def test_close_gives_up_after_timeout(harness: Harness, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="fraudintel.api.deps")
    release = threading.Event()
    started = threading.Event()

    def job() -> None:
        with harness.c.jobs.track():
            started.set()
            release.wait(5)

    t = threading.Thread(target=job)
    t.start()
    started.wait(2)
    t0 = time.monotonic()
    harness.c.close(drain_timeout_s=0.2)
    assert time.monotonic() - t0 < 2
    assert "closing with investigations still running" in caplog.text
    release.set()
    t.join(2)


# ----------------------------------------------------------------------------- R5: concurrency cap


class BlockingService:
    def __init__(self) -> None:
        self.release = threading.Event()
        self.lock = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.done: list[str] = []

    def run(self, investigation_id: str) -> None:
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        self.release.wait(5)
        with self.lock:
            self.active -= 1
            self.done.append(investigation_id)


def test_background_runs_are_capped_globally(inv_repo: InvestigationsRepo) -> None:
    assert deps.MAX_CONCURRENT_INVESTIGATIONS == 2
    service = BlockingService()
    jobs = InFlightJobs()
    threads = [
        threading.Thread(
            target=inv_routes.run_investigation_job, args=(service, inv_repo, f"INV-{i:012x}", jobs)
        )
        for i in range(5)
    ]
    for t in threads:
        t.start()
    deadline = time.monotonic() + 2
    while jobs.count < 5 and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.2)
    assert jobs.count == 5  # all accepted (nothing rejected) ...
    assert service.active == 2  # ... but only two run at once; the rest wait for a slot
    service.release.set()
    for t in threads:
        t.join(5)
    assert len(service.done) == 5 and service.max_active == 2
    assert jobs.wait_idle(1)


def test_queued_jobs_give_up_when_closing(
    inv_repo: InvestigationsRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inv_routes, "SLOT_POLL_S", 0.05)
    service = BlockingService()
    jobs = InFlightJobs()
    threads = [
        threading.Thread(
            target=inv_routes.run_investigation_job, args=(service, inv_repo, f"INV-{i:012x}", jobs)
        )
        for i in range(3)
    ]
    for t in threads:
        t.start()
    deadline = time.monotonic() + 2
    while service.active < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    jobs.begin_close()
    service.release.set()
    for t in threads:
        t.join(5)
    assert jobs.wait_idle(1)
    assert len(service.done) == 2  # the queued third job never started


def test_start_request_is_not_blocked_by_full_slots(
    client: TestClient, ingested_transactions: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With every slot taken, POST /investigations still answers 202 (the job waits in its thread)."""
    started: list[tuple[Any, ...]] = []
    monkeypatch.setattr(inv_routes, "run_investigation_job", lambda *a: started.append(a))
    for _ in range(deps.MAX_CONCURRENT_INVESTIGATIONS):
        deps.INVESTIGATION_SLOTS.acquire()
    try:
        r = client.post(f"{API}/investigations", json={"transaction_id": "TXN-00000001"}, headers=AUTH)
    finally:
        for _ in range(deps.MAX_CONCURRENT_INVESTIGATIONS):
            deps.INVESTIGATION_SLOTS.release()
    assert r.status_code == 202
    assert len(started) == 1 and isinstance(started[0][3], InFlightJobs)


# ----------------------------------------------------------------------------- I-03: headers


@pytest.mark.parametrize(
    ("method", "path", "headers"),
    [
        ("GET", f"{API}/health", {}),
        ("GET", f"{API}/transactions", AUTH),
        ("GET", f"{API}/transactions", {}),  # 401 responses too
        ("GET", f"{API}/no-such-route", AUTH),
    ],
)
def test_security_headers_on_api_responses(
    client: TestClient, method: str, path: str, headers: dict[str, str]
) -> None:
    r = client.request(method, path, headers=headers)
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["Referrer-Policy"] == "no-referrer"
    assert r.headers["Cache-Control"] == "no-store"


def test_security_headers_not_duplicated(client: TestClient) -> None:
    r = client.get(f"{API}/health")
    for name, _ in SECURITY_HEADERS:
        assert len(r.headers.get_list(name.decode())) == 1


def test_security_headers_on_413(client: TestClient) -> None:
    r = client.post(
        f"{API}/transactions/ingest",
        content=b"x" * (MAX_BODY_BYTES + 1),
        headers={**AUTH, "content-type": "application/json"},
    )
    assert r.status_code == 413
    assert r.headers["Cache-Control"] == "no-store"
