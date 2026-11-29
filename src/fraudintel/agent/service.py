"""``InvestigationService``: create / run / decide investigations (ARCHITECTURE.md 4.5, 6.4).

* ``create`` validates the transaction, is idempotent per transaction (returns the active one) and
  writes the ``investigation_started`` audit row.
* ``run`` drives the graph to the ``human_review`` interrupt and stores ``awaiting_approval``; any
  exception marks the investigation ``failed`` (+ ``investigation_failed`` audit row).
* ``decide`` requires ``awaiting_approval`` (else ``ConflictError``), validates the decision,
  resumes the graph with ``Command(resume=...)`` and stores the ``completed`` investigation.
  A per-investigation lock prevents double resume from concurrent requests; the DB status check
  makes it idempotent across restarts. A failed finalisation never loses the analyst's decision
  (it stays attached, retryable); see ``InvestigationService.decide``.

Nothing is finalised without a human decision (AC7/AC8).
"""

from __future__ import annotations

import logging
import threading
import weakref
from typing import TYPE_CHECKING, Any, ClassVar, NoReturn

import pydantic
from langgraph.types import Command

from fraudintel.agent.graph import HUMAN_REVIEW_NODE, build_graph, thread_config
from fraudintel.agent.nodes import AgentDeps, investigation_from_state
from fraudintel.domain.investigation import (
    AuditEvent,
    Decision,
    DecisionType,
    Investigation,
    InvestigationStatus,
    RecommendedAction,
    new_investigation_id,
    utc_now,
)
from fraudintel.errors import ConflictError, FraudIntelError, NotFoundError, ValidationError

if TYPE_CHECKING:
    from langgraph.checkpoint.base import BaseCheckpointSaver

    from fraudintel.config import Settings
    from fraudintel.llm.base import LLMProvider

__all__ = ["FinalizationError", "InvestigationService"]

log = logging.getLogger(__name__)

_ERROR_MAX_CHARS = 300
_FINALIZE_NODE = "finalize"


class FinalizationError(FraudIntelError):
    """The analyst decision was saved but finalisation (report / audit) failed.

    Retryable: the investigation stays ``awaiting_approval`` with the decision attached and an
    ``error`` note; resubmitting the same decision completes it. Mapped to HTTP 503 with code
    ``finalize_failed`` by the central API error handler (any ``FraudIntelError`` subclass)."""

    default_code = "finalize_failed"
    http_status = 503


def _reason(exc: BaseException) -> str:
    """Short, safe reason (no stack traces / prompts / paths)."""
    return exc.message if isinstance(exc, FraudIntelError) else type(exc).__name__


def _short_error(exc: BaseException) -> str:
    """Short, safe error text for the read model."""
    return f"investigation failed: {_reason(exc)}"[:_ERROR_MAX_CHARS]


def _same_decision(a: Decision, b: Decision) -> bool:
    """Same analyst decision (``decided_at`` ignored, notes compared without outer whitespace)."""
    return (
        a.decision is b.decision
        and a.final_action == b.final_action
        and a.analyst == b.analyst
        and a.notes.strip() == b.notes.strip()
    )


class InvestigationService:
    _shared_create_lock: ClassVar[threading.Lock] = threading.Lock()
    _shared_locks: ClassVar[weakref.WeakValueDictionary[str, threading.Lock]] = weakref.WeakValueDictionary()
    _shared_locks_guard: ClassVar[threading.Lock] = threading.Lock()

    def __init__(
        self,
        settings: Settings,
        scorer: Any,
        retriever: Any,
        llm: LLMProvider,
        txn_repo: Any,
        inv_repo: Any,
        checkpointer: BaseCheckpointSaver,
    ) -> None:
        self.settings = settings
        self.txn_repo = txn_repo
        self.inv_repo = inv_repo
        self.deps = AgentDeps(
            settings=settings,
            scorer=scorer,
            retriever=retriever,
            llm=llm,
            txn_repo=txn_repo,
            inv_repo=inv_repo,
        )
        self.graph = build_graph(self.deps, checkpointer)
        # Process-wide (class-level) registries (review N1): the API rebuilds the service when the
        # retriever / LLM changes, and a decide() racing that rebuild must still serialise with the
        # old instance. Investigation ids are random, so sharing across instances is harmless.
        self._create_lock = InvestigationService._shared_create_lock
        self._locks = InvestigationService._shared_locks
        self._locks_guard = InvestigationService._shared_locks_guard
        # Weak values (fix R8): an entry lives only while some caller holds a reference to the lock
        # (the ``with`` statement keeps one until ``__exit__``), so entries of finished / terminal
        # investigations disappear instead of accumulating. A lock nobody references cannot be
        # held, so creating a fresh one later is equivalent. ``WeakValueDictionary`` removal only
        # deletes a key whose stored weakref is dead, so it never drops a newer live lock.

    # ------------------------------------------------------------------ helpers
    def _lock_for(self, investigation_id: str) -> threading.Lock:
        """Per-investigation lock; the caller must keep the returned reference while using it."""
        with self._locks_guard:
            lock = self._locks.get(investigation_id)
            if lock is None:
                lock = threading.Lock()
                self._locks[investigation_id] = lock
            return lock

    def _audit(self, inv: Investigation, event: AuditEvent, actor: str, details: dict[str, Any]) -> None:
        self.inv_repo.append_audit(inv.investigation_id, inv.transaction_id, event.value, actor, details)

    def _mark_failed(self, inv: Investigation, error: str) -> Investigation:
        failed = Investigation.model_validate(
            {
                **inv.model_dump(),
                "status": InvestigationStatus.FAILED,
                "error": error,
                "updated_at": utc_now(),
            }
        )
        self.inv_repo.save(failed)
        self._audit(failed, AuditEvent.INVESTIGATION_FAILED, "system", {"error": error})
        return failed

    # ------------------------------------------------------------------ queries
    def get(self, investigation_id: str) -> Investigation:
        inv = self.inv_repo.get(investigation_id)
        if inv is None:
            raise NotFoundError(f"Investigation {investigation_id} not found")
        return inv

    def list(
        self, status: InvestigationStatus | None = None, limit: int = 50, offset: int = 0
    ) -> list[Investigation]:
        return self.inv_repo.list(status, limit=limit, offset=offset)

    # ------------------------------------------------------------------ lifecycle
    def create(self, transaction_id: str) -> Investigation:
        """New RUNNING investigation, or the existing active one for this transaction."""
        if self.txn_repo.get(transaction_id) is None:
            raise NotFoundError(f"Transaction {transaction_id} not found")
        with self._create_lock:
            active = self.inv_repo.active_for_txn(transaction_id)
            if active is not None:
                return active
            inv = Investigation(
                investigation_id=new_investigation_id(),
                transaction_id=transaction_id,
                status=InvestigationStatus.RUNNING,
            )
            self.inv_repo.save(inv)
        self._audit(
            inv, AuditEvent.INVESTIGATION_STARTED, "system", {"llm": getattr(self.deps.llm, "name", "?")}
        )
        return inv

    def run(self, investigation_id: str) -> Investigation:
        """Run the graph to the human-review interrupt. Non-RUNNING investigations are returned as-is."""
        with self._lock_for(investigation_id):
            inv = self.get(investigation_id)
            if inv.status is not InvestigationStatus.RUNNING:
                return inv
            config = thread_config(investigation_id)
            try:
                self.graph.invoke(
                    {"investigation_id": investigation_id, "transaction_id": inv.transaction_id},
                    config,
                    durability="sync",
                )
                snapshot = self.graph.get_state(config)
                values = dict(snapshot.values)
                if values.get("error"):
                    return self._mark_failed(
                        investigation_from_state(inv, values, InvestigationStatus.RUNNING),
                        f"investigation failed: {values['error']}"[:_ERROR_MAX_CHARS],
                    )
                if HUMAN_REVIEW_NODE not in snapshot.next:
                    return self._mark_failed(inv, "investigation failed: workflow ended without human review")
                awaiting = investigation_from_state(inv, values, InvestigationStatus.AWAITING_APPROVAL)
            except Exception as exc:
                log.error(
                    "investigation run failed",
                    exc_info=exc,
                    extra={"investigation_id": investigation_id},
                )
                return self._mark_failed(self.inv_repo.get(investigation_id) or inv, _short_error(exc))
            self.inv_repo.save(awaiting)
            rec = awaiting.recommendation
            self._audit(
                awaiting,
                AuditEvent.AWAITING_APPROVAL,
                "system",
                {
                    "recommended_action": rec.action.value if rec else None,
                    "probability": awaiting.score.probability if awaiting.score else None,
                    "narrative_source": awaiting.narrative_source,
                    "evidence_ids": [e.chunk_id for e in awaiting.evidence],
                },
            )
            return awaiting

    def start(self, transaction_id: str) -> Investigation:
        """``create`` + ``run`` synchronously (tests / CLI)."""
        inv = self.create(transaction_id)
        if inv.status is InvestigationStatus.RUNNING:
            return self.run(inv.investigation_id)
        return inv

    def decide(
        self,
        investigation_id: str,
        decision: DecisionType | str,
        analyst: str,
        notes: str = "",
        final_action: RecommendedAction | str | None = None,
    ) -> Investigation:
        """Record the analyst decision and resume the workflow to completion.

        Requires ``awaiting_approval`` (else ``ConflictError``). An invalid decision raises
        ``ValidationError`` and changes nothing. What happens next depends on the checkpoint:

        * ``next == ("human_review",)`` (normal path): the workflow is resumed with the decision,
          ``finalize`` writes the report and the audit rows, and the ``completed`` investigation is
          stored and returned.
        * ``next == ("finalize",)`` (retry): an earlier call resumed the workflow but finalisation
          failed. The decision stored in the checkpoint is authoritative; a second, different
          decision is never applied. If the caller's decision differs (decision type, final action,
          analyst or notes) ``ConflictError`` is raised. If it is the same, ``finalize`` is re-run
          (``invoke(None)``) and the ``completed`` investigation is returned. ``finalize`` is
          idempotent, so there is exactly one ``decision_recorded`` audit row.
        * ``next == ()`` with ``final_action`` and ``report_path`` in the checkpoint (fix R4): the
          workflow completed but the process stopped before the read model was saved. The
          ``completed`` investigation is persisted from the checkpoint and ``ConflictError``
          ("already decided") is raised.
        * anything else: no resumable checkpoint; the investigation is marked ``failed`` and
          ``ConflictError`` is raised (start a new investigation).

        Failure (fix R1): if resuming or finalising raises, the investigation is NOT marked failed.
        It stays ``awaiting_approval`` with the analyst's ``decision`` attached and an ``error``
        note, and ``FinalizationError`` (HTTP 503, code ``finalize_failed``) is raised. Submitting
        the same decision again retries finalisation as described above; a different decision is
        rejected with ``ConflictError``.
        """
        with self._lock_for(investigation_id):
            inv = self.get(investigation_id)
            if inv.status is not InvestigationStatus.AWAITING_APPROVAL:
                raise ConflictError(
                    f"Investigation {investigation_id} is not awaiting approval (status {inv.status.value})"
                )
            config = thread_config(investigation_id)
            snapshot = self.graph.get_state(config)
            pending = tuple(snapshot.next)
            values = dict(snapshot.values)

            if not pending and values.get("final_action") and values.get("report_path"):
                self._recover_completed(inv, values)  # always raises ConflictError

            dec = self._validated_decision(decision, analyst, notes, final_action)

            retry_finalize = pending == (_FINALIZE_NODE,)
            if retry_finalize:
                stored = _checkpoint_decision(values)
                resumable = stored is not None
            elif HUMAN_REVIEW_NODE in pending:
                stored = inv.decision  # set if an earlier attempt failed before the resume was saved
                resumable = True
            else:
                stored, resumable = None, False
            if not resumable:
                self._mark_failed(
                    inv, "investigation failed: workflow checkpoint missing; start a new investigation"
                )
                raise ConflictError(f"Investigation {investigation_id} has no resumable checkpoint")
            if stored is not None and not _same_decision(stored, dec):
                raise ConflictError(
                    f"Investigation {investigation_id} already has a {stored.decision.value} decision by "
                    f"{stored.analyst} awaiting finalisation; resubmit the same decision to retry",
                    context={"investigation_id": investigation_id},
                )
            effective = stored or dec

            try:
                if retry_finalize:
                    self.graph.invoke(None, config, durability="sync")
                else:
                    self.graph.invoke(
                        Command(resume=effective.model_dump(mode="json")), config, durability="sync"
                    )
                values = dict(self.graph.get_state(config).values)
                completed = investigation_from_state(inv, values, InvestigationStatus.COMPLETED)
            except Exception as exc:
                log.error(
                    "investigation finalize failed; decision kept for retry",
                    exc_info=exc,
                    extra={"investigation_id": investigation_id, "decision": effective.decision.value},
                )
                self._keep_decision_pending(inv, effective, exc)
                raise FinalizationError(
                    f"Decision saved for {investigation_id} but finalisation failed "
                    f"({type(exc).__name__}); resubmit the same decision to retry",
                    context={"investigation_id": investigation_id},
                ) from exc
            self.inv_repo.save(completed)
            return completed

    # ------------------------------------------------------------------ decide helpers
    @staticmethod
    def _validated_decision(
        decision: DecisionType | str,
        analyst: str,
        notes: str,
        final_action: RecommendedAction | str | None,
    ) -> Decision:
        try:
            return Decision(
                decision=DecisionType(decision),
                analyst=analyst,
                notes=notes or "",
                final_action=RecommendedAction(final_action) if final_action is not None else None,
                decided_at=utc_now(),
            )
        except (pydantic.ValidationError, ValueError) as exc:
            errors = exc.errors() if isinstance(exc, pydantic.ValidationError) else [{"msg": str(exc)}]
            detail = "; ".join(str(e.get("msg", "")) for e in errors)[:_ERROR_MAX_CHARS]
            raise ValidationError(f"Invalid decision: {detail}") from exc

    def _keep_decision_pending(self, inv: Investigation, decision: Decision, exc: BaseException) -> None:
        """Persist the analyst's decision on the still-``awaiting_approval`` investigation (R1)."""
        note = (
            f"finalization failed: {type(exc).__name__}; the decision is saved, "
            "resubmit the same decision to retry"
        )[:_ERROR_MAX_CHARS]
        try:
            pending = Investigation.model_validate(
                {
                    **inv.model_dump(),
                    "status": InvestigationStatus.AWAITING_APPROVAL,
                    "decision": decision,
                    "final_action": None,
                    "report_path": None,
                    "error": note,
                    "updated_at": utc_now(),
                }
            )
            self.inv_repo.save(pending)
        except Exception as save_exc:  # the checkpoint still holds the decision if the resume ran
            log.error(
                "could not persist the pending decision",
                exc_info=save_exc,
                extra={"investigation_id": inv.investigation_id},
            )

    def _recover_completed(self, inv: Investigation, values: dict[str, Any]) -> NoReturn:
        """R4: the checkpoint is complete but the read model is not; persist it, then raise."""
        try:
            completed = investigation_from_state(inv, values, InvestigationStatus.COMPLETED)
        except Exception as exc:
            log.error(
                "completed checkpoint could not be recovered",
                exc_info=exc,
                extra={"investigation_id": inv.investigation_id},
            )
            self._mark_failed(inv, "investigation failed: completed checkpoint is unreadable")
            raise ConflictError(f"Investigation {inv.investigation_id} has no resumable checkpoint") from exc
        self.inv_repo.save(completed)
        log.warning(
            "recovered completed investigation from checkpoint",
            extra={"investigation_id": inv.investigation_id},
        )
        raise ConflictError(
            f"Investigation {inv.investigation_id} was already decided "
            f"({completed.final_action.value if completed.final_action else '-'}); "
            "the completed result was recovered",
            context={"investigation_id": inv.investigation_id},
        )


def _checkpoint_decision(values: dict[str, Any]) -> Decision | None:
    """The decision stored in the checkpoint by ``human_review`` (``None`` if missing/invalid)."""
    raw = values.get("decision")
    if not raw:
        return None
    try:
        return Decision.model_validate(raw)
    except pydantic.ValidationError:
        log.error("checkpoint holds an invalid decision")
        return None
