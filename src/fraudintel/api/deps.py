"""Dependencies: API-key auth and injectable service providers (ARCHITECTURE.md section 4.7, ADR-010).

Routes never construct services themselves. They depend on the ``get_*`` providers below, which read from
the ``ServiceContainer`` built in the app lifespan. Tests replace any provider with
``app.dependency_overrides[get_scorer] = lambda: FakeScorer()``.

The ML / RAG / agent components are imported **lazily** on first use, so the API starts even when a component
is not installed or not trained yet. Endpoints that need a missing component return 503 with a clear message,
and ``/health`` reports what is available.
"""

from __future__ import annotations

import importlib
import logging
import secrets
import sqlite3
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request, Security, status
from fastapi.security import APIKeyHeader

from fraudintel.api.errors import ComponentUnavailableError
from fraudintel.config import Settings, get_settings
from fraudintel.errors import FraudIntelError, ModelNotTrainedError
from fraudintel.storage.db import Database
from fraudintel.storage.investigations_repo import InvestigationsRepo
from fraudintel.storage.policy_chunks_repo import PolicyChunksRepo
from fraudintel.storage.scores_repo import ScoresRepo
from fraudintel.storage.transactions_repo import TransactionsRepo

__all__ = [
    "API_KEY_HEADER",
    "CLOSE_DRAIN_TIMEOUT_S",
    "INVESTIGATION_SLOTS",
    "MAX_CONCURRENT_INVESTIGATIONS",
    "MAX_QUEUED_INVESTIGATIONS",
    "InFlightJobs",
    "IngestFn",
    "NullRetriever",
    "ServiceContainer",
    "ServicesDep",
    "SettingsDep",
    "get_app_settings",
    "get_chunks_repo",
    "get_ingest_fn",
    "get_inv_repo",
    "get_investigation_service",
    "get_registry",
    "get_retriever",
    "get_scorer",
    "get_scores_repo",
    "get_services",
    "get_txn_repo",
    "require_api_key",
]

log = logging.getLogger(__name__)

API_KEY_HEADER = "X-API-Key"
IngestFn = Callable[[Sequence[dict[str, Any]]], Any]

# Module-level constants (not settings: config.py is owned by another area; see report).
MAX_CONCURRENT_INVESTIGATIONS = 2
"""Process-wide cap on investigation graphs running at once; excess background jobs wait for a slot."""
INVESTIGATION_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENT_INVESTIGATIONS)
MAX_QUEUED_INVESTIGATIONS = 8
"""Cap on background investigation jobs in flight (running + waiting for a slot). Each waiting job holds
an AnyIO threadpool worker shared with sync endpoints, so the queue is bounded: beyond it,
``POST /investigations`` answers 503 (review N2)."""
CLOSE_DRAIN_TIMEOUT_S = 10.0
"""How long ``ServiceContainer.close`` waits for in-flight background investigations before closing."""


class NullRetriever:
    """Retriever used when the real one cannot be built: investigations still run, with no evidence
    (ARCHITECTURE.md section 6.5: retrieval must never fail an investigation)."""

    name = "null"

    def search(self, query: str, k: int = 4, *, sources: list[str] | None = None) -> list[Any]:
        return []


_NULL_RETRIEVER = NullRetriever()


def _llm_key(llm: Any) -> tuple[str, str]:
    """Identity of an LLM provider selection: class + ``name`` (e.g. ``("OllamaLLM", "ollama:llama3.2:3b")``)."""
    return type(llm).__name__, str(getattr(llm, "name", "") or "")


class InFlightJobs:
    """Counts background investigation jobs so shutdown can wait for them before closing resources."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._count = 0
        self._closing = False

    @property
    def count(self) -> int:
        with self._cond:
            return self._count

    @property
    def closing(self) -> bool:
        with self._cond:
            return self._closing

    @contextmanager
    def track(self) -> Iterator[None]:
        with self._cond:
            self._count += 1
        try:
            yield
        finally:
            with self._cond:
                self._count -= 1
                self._cond.notify_all()

    def begin_close(self) -> None:
        """Jobs still waiting for a concurrency slot give up instead of starting."""
        with self._cond:
            self._closing = True
            self._cond.notify_all()

    def wait_idle(self, timeout: float) -> bool:
        """``True`` if no job is in flight within ``timeout`` seconds."""
        with self._cond:
            return self._cond.wait_for(lambda: self._count == 0, timeout=timeout)


def _load(module: str, attr: str, component: str) -> Any:
    """Import ``module.attr`` or raise a 503 ``ComponentUnavailableError`` naming the component."""
    try:
        return getattr(importlib.import_module(module), attr)
    except (ImportError, AttributeError) as exc:
        log.warning(
            "component unavailable",
            extra={"component": component, "component_module": module, "reason": str(exc)},
        )
        raise ComponentUnavailableError(
            f"{component} is not available on this server ({module}.{attr} could not be loaded)"
        ) from exc


def _optional_attr(module: str, attr: str) -> Any | None:
    try:
        return getattr(importlib.import_module(module), attr, None)
    except ImportError:
        return None


def _close_quietly(obj: Any) -> None:
    """Call ``obj.close()`` if it exists; providers' ``close`` is idempotent and reopens lazily."""
    close = getattr(obj, "close", None)
    if callable(close):
        try:
            close()
        except Exception as exc:
            log.debug("provider close failed", extra={"reason": type(exc).__name__})


class ServiceContainer:
    """Holds the repositories and lazily-built domain services for one app instance. Thread-safe."""

    def __init__(self, settings: Settings, db: Database) -> None:
        self.settings = settings
        self.db = db
        self.txn_repo = TransactionsRepo(db)
        self.scores_repo = ScoresRepo(db)
        self.inv_repo = InvestigationsRepo(db)
        self.chunks_repo = PolicyChunksRepo(db)
        self.jobs = InFlightJobs()
        self._lock = threading.RLock()
        self._registry: Any = None
        self._scorer: Any = None
        self._scorer_version: str | None = None
        self._scorer_failed_version: str | None = None
        self._retriever: Any = None
        self._retriever_index_stamp: str | None = None
        self._retriever_failed = False
        self._retriever_failed_stamp: str | None = None
        self._inv_service: Any = None
        self._inv_service_retriever: Any = None
        self._inv_service_llm_key: tuple[str, str] | None = None
        self._checkpoint_conn: sqlite3.Connection | None = None
        self._checkpointer: Any = None

    # ------------------------------------------------------------------ ML
    def registry(self) -> Any:
        with self._lock:
            if self._registry is None:
                cls = _load("fraudintel.ml.registry", "ModelRegistry", "Model registry")
                self._registry = cls(self.settings.models_dir)
            return self._registry

    def current_model_version(self) -> str | None:
        """Promoted model version, or ``None`` if untrained / registry unavailable. Never raises."""
        try:
            return self.registry().current_version()
        except Exception as exc:
            log.debug("model version unavailable", extra={"reason": type(exc).__name__})
            return None

    def scorer(self) -> Any:
        """The scorer for the promoted model. A version that failed to load is not retried until the
        registry's current version changes; meanwhile the previously loaded scorer keeps serving."""
        with self._lock:
            current = self.registry().current_version()
            if current is None:
                raise ModelNotTrainedError(
                    "No trained model is available. Run 'python -m fraudintel.cli train' first."
                )
            if self._scorer is not None and current == self._scorer_version:
                return self._scorer
            if current == self._scorer_failed_version:
                if self._scorer is not None:
                    return self._scorer  # keep serving the old model
                raise ComponentUnavailableError(
                    f"Model {current} could not be loaded; promote or retrain a model (see API logs)"
                )
            try:
                if self._scorer is None:
                    cls = _load("fraudintel.ml.scoring", "FraudScorer", "Fraud scorer")
                    self._scorer = cls(self.settings, self.registry(), self.txn_repo)
                else:
                    # A newer model was promoted (e.g. by `cli retrain`) while the API was running.
                    self._scorer.reload()
            except ComponentUnavailableError:
                raise  # module missing: not version-specific, nothing to remember
            except Exception as exc:
                self._scorer_failed_version = current
                log.error(
                    "model load failed; not retrying until a different version is promoted",
                    extra={
                        "model_version": current,
                        "serving_version": self._scorer_version,
                        "reason": type(exc).__name__,
                    },
                )
                if self._scorer is not None:
                    return self._scorer
                raise
            self._scorer_version = current
            self._scorer_failed_version = None
            log.info("scorer loaded", extra={"model_version": current})
            return self._scorer

    # ------------------------------------------------------------------ RAG
    def _index_stamp(self) -> str | None:
        meta = self.chunks_repo.meta()
        return f"{meta.get('indexed_at')}|{meta.get('embedder')}|{meta.get('n_chunks')}" if meta else None

    def retriever(self) -> Any:
        """The policy retriever, rebuilt whenever the index changes. Raises if it cannot be built."""
        with self._lock:
            stamp = self._index_stamp()
            if self._retriever is not None and stamp == self._retriever_index_stamp:
                return self._retriever
            try:
                retriever = self._build_retriever()
            except Exception:
                self._retriever_failed, self._retriever_failed_stamp = True, stamp
                raise
            self._retriever = retriever
            self._retriever_index_stamp = stamp
            self._retriever_failed, self._retriever_failed_stamp = False, None
            return self._retriever

    def _investigation_retriever(self) -> Any:
        """Retriever for the agent: the real one, or a :class:`NullRetriever` if it cannot be built.

        A failed build is not retried until the policy index changes (so a broken RAG component does not
        cost a rebuild attempt on every request)."""
        try:
            stamp = self._index_stamp()
        except Exception as exc:
            log.warning("policy index metadata unavailable", extra={"reason": type(exc).__name__})
            return _NULL_RETRIEVER
        if self._retriever_failed and stamp == self._retriever_failed_stamp:
            return _NULL_RETRIEVER
        try:
            return self.retriever()
        except Exception as exc:
            log.warning(
                "policy retriever unavailable; investigations will run without policy evidence",
                extra={"reason": type(exc).__name__},
            )
            return _NULL_RETRIEVER

    def _build_retriever(self) -> Any:
        builder = _optional_attr("fraudintel.rag.retriever", "build_retriever")
        if callable(builder):
            return builder(self.settings)
        cls = _load("fraudintel.rag.retriever", "PolicyRetriever", "Policy retriever")
        from_settings = getattr(cls, "from_settings", None)
        if callable(from_settings):
            return from_settings(self.settings)
        store_cls = _load("fraudintel.rag.vector_store", "VectorStore", "Policy vector store")
        get_embedder = _load("fraudintel.llm.factory", "get_embedder", "Embedding provider factory")
        store = store_cls(self.chunks_repo)
        embedder = get_embedder(self.settings, for_index_name=self.chunks_repo.meta().get("embedder"))
        return cls(store, embedder)

    # ------------------------------------------------------------------ agent
    def investigation_service(self) -> Any:
        """The cached ``InvestigationService``. It is rebuilt (sharing the one checkpointer) whenever the
        retriever it was built with is no longer current (e.g. after ``cli index-policies``) or the LLM
        provider selection changed (e.g. Ollama came up after the API started with the template LLM).

        ``get_llm`` is consulted on every call; in ``auto`` mode its health probe is cached for
        ``settings.llm_probe_ttl_s`` seconds, so this costs no network round-trip per request."""
        # Resolved outside the container lock (review N3): in ``auto`` mode a probe-cache miss does a
        # network round-trip that must not block every other scorer/retriever/service lookup.
        get_llm = _load("fraudintel.llm.factory", "get_llm", "LLM provider factory")
        llm = get_llm(self.settings)  # before the checkpointer: a failure here opens no connection
        llm_key = _llm_key(llm)
        with self._lock:
            scorer = self.scorer()  # raises 503 when no model is trained (contract: 503 on start)
            retriever = self._investigation_retriever()
            if (
                self._inv_service is None
                or retriever is not self._inv_service_retriever
                or llm_key != self._inv_service_llm_key
            ):
                rebuilt = self._inv_service is not None
                self._inv_service = self._build_investigation_service(scorer, retriever, llm)
                self._inv_service_retriever = retriever
                self._inv_service_llm_key = llm_key
                if rebuilt:
                    log.info(
                        "investigation service rebuilt with the current retriever / LLM",
                        extra={"llm": llm_key[1] or llm_key[0]},
                    )
                return self._inv_service
            service = self._inv_service
        if getattr(service, "deps", None) is not None and service.deps.llm is not llm:
            _close_quietly(llm)  # the fresh provider is unused: release any pooled client (review N4)
        return service

    def _get_checkpointer(self) -> Any:
        """The LangGraph checkpointer, created once. Its connection is closed if construction fails."""
        if self._checkpointer is not None:
            return self._checkpointer
        saver_cls = _load("langgraph.checkpoint.sqlite", "SqliteSaver", "LangGraph SqliteSaver")
        self.settings.checkpoint_db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.settings.checkpoint_db_path), check_same_thread=False)
        try:
            checkpointer = saver_cls(conn)
        except BaseException:
            conn.close()
            raise
        self._checkpoint_conn, self._checkpointer = conn, checkpointer
        return checkpointer

    def _build_investigation_service(self, scorer: Any, retriever: Any, llm: Any) -> Any:
        cls = _load("fraudintel.agent.service", "InvestigationService", "Investigation service")
        return cls(
            self.settings,
            scorer,
            retriever,
            llm,
            self.txn_repo,
            self.inv_repo,
            self._get_checkpointer(),
        )

    # ------------------------------------------------------------------ ingest
    def ingest_fn(self) -> IngestFn:
        ingest_records = _load("fraudintel.data.ingest", "ingest_records", "Transaction ingestion")
        return lambda records: ingest_records(records, self.txn_repo)

    # ------------------------------------------------------------------ health
    def llm_status(self) -> dict[str, Any]:
        get_llm = _optional_attr("fraudintel.llm.factory", "get_llm")
        if not callable(get_llm):
            return {"provider": None, "available": False}
        try:
            llm = get_llm(self.settings)
            return {"provider": str(getattr(llm, "name", "unknown")), "available": bool(llm.is_available())}
        except Exception as exc:
            log.warning("llm status probe failed", extra={"reason": type(exc).__name__})
            return {"provider": None, "available": False}

    def embedder_status(self) -> dict[str, Any]:
        get_embedder = _optional_attr("fraudintel.llm.factory", "get_embedder")
        if not callable(get_embedder):
            return {"name": None, "available": False}
        try:
            emb = get_embedder(self.settings)
            if emb is None:
                return {"name": None, "available": False}
            return {"name": str(getattr(emb, "name", "unknown")), "available": bool(emb.is_available())}
        except Exception as exc:
            log.warning("embedder status probe failed", extra={"reason": type(exc).__name__})
            return {"name": None, "available": False}

    def policy_index_status(self) -> dict[str, Any]:
        try:
            meta = self.chunks_repo.meta()
            return {"chunks": self.chunks_repo.count(), "embedder": meta.get("embedder")}
        except FraudIntelError:
            return {"chunks": 0, "embedder": None}

    # ------------------------------------------------------------------ lifecycle
    def mark_orphaned_investigations_failed(self) -> int:
        """Restart safety (section 6.4): RUNNING investigations cannot resume after a restart."""
        failed = self.inv_repo.mark_stale_running_failed(error="interrupted by restart")
        for inv in failed:
            self.inv_repo.append_audit(
                inv.investigation_id,
                inv.transaction_id,
                "investigation_failed",
                "system",
                {"error": "interrupted by restart"},
            )
        return len(failed)

    def close(self, drain_timeout_s: float = CLOSE_DRAIN_TIMEOUT_S) -> None:
        """Wait (bounded) for in-flight background investigations, then release resources.

        Jobs still queued for a concurrency slot are told to give up; anything left ``running`` is marked
        failed at the next startup (``mark_orphaned_investigations_failed``)."""
        self.jobs.begin_close()
        if not self.jobs.wait_idle(drain_timeout_s):
            log.warning(
                "closing with investigations still running",
                extra={"in_flight": self.jobs.count, "timeout_s": drain_timeout_s},
            )
        with self._lock:
            if self._inv_service is not None and getattr(self._inv_service, "deps", None) is not None:
                _close_quietly(self._inv_service.deps.llm)
            if self._checkpoint_conn is not None:
                try:
                    self._checkpoint_conn.close()
                finally:
                    self._checkpoint_conn = None
                    self._checkpointer = None
            self._inv_service = None
            self._inv_service_retriever = None
            self._inv_service_llm_key = None
            self._scorer = None
            self._retriever = None


# ============================================================================ providers


def get_app_settings(request: Request) -> Settings:
    settings = getattr(request.app.state, "settings", None)
    return settings if isinstance(settings, Settings) else get_settings()


def get_services(request: Request) -> ServiceContainer:
    services = getattr(request.app.state, "services", None)
    if services is None:
        raise ComponentUnavailableError("API services are not initialised (lifespan did not run)")
    return services


SettingsDep = Annotated[Settings, Depends(get_app_settings)]
ServicesDep = Annotated[ServiceContainer, Depends(get_services)]


def get_txn_repo(services: ServicesDep) -> TransactionsRepo:
    return services.txn_repo


def get_scores_repo(services: ServicesDep) -> ScoresRepo:
    return services.scores_repo


def get_inv_repo(services: ServicesDep) -> InvestigationsRepo:
    return services.inv_repo


def get_chunks_repo(services: ServicesDep) -> PolicyChunksRepo:
    return services.chunks_repo


def get_registry(services: ServicesDep) -> Any:
    """``ml.registry.ModelRegistry`` (section 4.3)."""
    return services.registry()


def get_scorer(services: ServicesDep) -> Any:
    """``ml.scoring.FraudScorer``; 503 if no model is trained or the module is missing."""
    return services.scorer()


def get_retriever(services: ServicesDep) -> Any:
    """``rag.retriever.PolicyRetriever`` (section 4.5)."""
    return services.retriever()


def get_investigation_service(services: ServicesDep) -> Any:
    """``agent.service.InvestigationService`` (section 4.5); 503 if no model is trained."""
    return services.investigation_service()


def get_ingest_fn(services: ServicesDep) -> IngestFn:
    """``records -> IngestReport`` bound to the transactions repo (section 4.4)."""
    return services.ingest_fn()


# ============================================================================ auth

_api_key_scheme = APIKeyHeader(
    name=API_KEY_HEADER,
    auto_error=False,
    description="Shared API key (FRAUDINTEL_API_KEY). Required on every endpoint except /health.",
)


def require_api_key(
    settings: SettingsDep,
    api_key: Annotated[str | None, Security(_api_key_scheme)],
) -> None:
    """401 when the header is missing/blank, 403 when it does not match (constant-time compare)."""
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Missing API key: send the {API_KEY_HEADER} header",
            headers={"WWW-Authenticate": "APIKey"},
        )
    expected = settings.api_key_value
    # Fail closed if the server has no key configured.
    if not expected or not secrets.compare_digest(api_key.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid API key")
