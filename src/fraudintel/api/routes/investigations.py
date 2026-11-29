"""Investigations: start (202 + background run, ADR-009), poll, list, decide, report download."""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, Path, Query
from fastapi.responses import Response

from fraudintel.api.deps import (
    INVESTIGATION_SLOTS,
    MAX_QUEUED_INVESTIGATIONS,
    InFlightJobs,
    ServicesDep,
    SettingsDep,
    get_inv_repo,
    get_investigation_service,
    get_txn_repo,
)
from fraudintel.api.errors import TooManyInvestigationsError
from fraudintel.api.presenters import load_report_markdown, public_investigation
from fraudintel.api.schemas import (
    DecisionRequest,
    ErrorResponse,
    InvestigationList,
    StartInvestigationRequest,
)
from fraudintel.domain.investigation import (
    INVESTIGATION_ID_PATTERN,
    Investigation,
    InvestigationStatus,
    utc_now,
)
from fraudintel.errors import ConflictError, NotFoundError
from fraudintel.storage.investigations_repo import InvestigationsRepo
from fraudintel.storage.transactions_repo import TransactionsRepo

log = logging.getLogger(__name__)

router = APIRouter(prefix="/investigations", tags=["investigations"])

InvId = Annotated[str, Path(pattern=INVESTIGATION_ID_PATTERN, description="e.g. INV-0123456789ab")]
ServiceDep = Annotated[Any, Depends(get_investigation_service)]
InvRepoDep = Annotated[InvestigationsRepo, Depends(get_inv_repo)]
TxnRepoDep = Annotated[TransactionsRepo, Depends(get_txn_repo)]


def _conflict_active(active: Investigation) -> ConflictError:
    return ConflictError(
        f"An active investigation already exists for {active.transaction_id}: {active.investigation_id} "
        f"(status {active.status.value})",
        context={"investigation_id": active.investigation_id},
    )


SLOT_POLL_S = 0.5
"""How often a job waiting for a concurrency slot re-checks whether the app is shutting down."""


def run_investigation_job(
    service: Any,
    inv_repo: InvestigationsRepo,
    investigation_id: str,
    jobs: InFlightJobs | None = None,
) -> None:
    """Background task: run the graph to the human-review interrupt.

    At most ``MAX_CONCURRENT_INVESTIGATIONS`` graphs run at once (process-wide semaphore); excess jobs
    wait here, in the worker thread, so the request that started them is never blocked. ``jobs`` lets
    shutdown wait for in-flight runs. ``service.run`` records failures itself; this wrapper is a safety
    net so a crash never leaves the investigation stuck in RUNNING."""
    tracker = jobs if jobs is not None else InFlightJobs()
    with tracker.track():
        while not INVESTIGATION_SLOTS.acquire(timeout=SLOT_POLL_S):
            if tracker.closing:
                _log_not_started(investigation_id)
                return
        if tracker.closing:
            # A slot freed up only because shutdown began: do not start new work now.
            INVESTIGATION_SLOTS.release()
            _log_not_started(investigation_id)
            return
        try:
            _run_and_guard(service, inv_repo, investigation_id)
        finally:
            INVESTIGATION_SLOTS.release()


def _log_not_started(investigation_id: str) -> None:
    log.warning(
        "shutting down before investigation started; it will be marked failed on restart",
        extra={"investigation_id": investigation_id},
    )


def _run_and_guard(service: Any, inv_repo: InvestigationsRepo, investigation_id: str) -> None:
    try:
        service.run(investigation_id)
    except Exception as exc:
        log.error("investigation run crashed", exc_info=exc, extra={"investigation_id": investigation_id})
        try:
            inv = inv_repo.get(investigation_id)
            if inv is not None and inv.status is InvestigationStatus.RUNNING:
                failed = inv.model_copy(
                    update={
                        "status": InvestigationStatus.FAILED,
                        "error": f"investigation failed: {type(exc).__name__}",
                        "updated_at": utc_now(),
                    }
                )
                inv_repo.save(failed)
                inv_repo.append_audit(
                    investigation_id,
                    inv.transaction_id,
                    "investigation_failed",
                    "system",
                    {"error": type(exc).__name__},
                )
        except Exception as inner:
            log.error("could not mark investigation failed", exc_info=inner)


@router.post(
    "",
    status_code=202,
    response_model=Investigation,
    summary="Start an investigation (runs in the background; poll GET /investigations/{id})",
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
)
def start_investigation(
    body: StartInvestigationRequest,
    background: BackgroundTasks,
    service: ServiceDep,
    txn_repo: TxnRepoDep,
    inv_repo: InvRepoDep,
    services: ServicesDep,
) -> Investigation:
    if not txn_repo.exists(body.transaction_id):
        raise NotFoundError(f"Transaction {body.transaction_id} not found")
    if services.jobs.count >= MAX_QUEUED_INVESTIGATIONS:
        # Bounded queue (review N2): checked before ``create`` so no RUNNING record is left behind.
        raise TooManyInvestigationsError(
            f"{services.jobs.count} investigations are already queued or running "
            f"(limit {MAX_QUEUED_INVESTIGATIONS}); retry shortly",
            context={"limit": MAX_QUEUED_INVESTIGATIONS},
        )
    active = inv_repo.active_for_txn(body.transaction_id)
    if active is not None:
        raise _conflict_active(active)
    inv = service.create(body.transaction_id)
    if inv.status is not InvestigationStatus.RUNNING:
        # The service is idempotent and returned an existing active investigation (race).
        raise _conflict_active(inv)
    background.add_task(run_investigation_job, service, inv_repo, inv.investigation_id, services.jobs)
    log.info(
        "investigation started",
        extra={"investigation_id": inv.investigation_id, "transaction_id": inv.transaction_id},
    )
    return public_investigation(inv)


@router.get("", response_model=InvestigationList, summary="List investigations (most recently updated first)")
def list_investigations(
    inv_repo: InvRepoDep,
    status: InvestigationStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0, le=10_000_000)] = 0,
) -> InvestigationList:
    return InvestigationList(
        items=[public_investigation(i) for i in inv_repo.list(status, limit=limit, offset=offset)],
        total=inv_repo.count(status),
        limit=limit,
        offset=offset,
    )


@router.get("/{investigation_id}", response_model=Investigation, summary="Get one investigation (poll)")
def get_investigation(investigation_id: InvId, inv_repo: InvRepoDep) -> Investigation:
    inv = inv_repo.get(investigation_id)
    if inv is None:
        raise NotFoundError(f"Investigation {investigation_id} not found")
    return public_investigation(inv)


@router.post(
    "/{investigation_id}/decision",
    response_model=Investigation,
    summary="Approve / reject / override the recommendation; finalises and renders the report",
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
)
def decide(
    investigation_id: InvId,
    body: DecisionRequest,
    service: ServiceDep,
    inv_repo: InvRepoDep,
) -> Investigation:
    current = inv_repo.get(investigation_id)
    if current is None:
        raise NotFoundError(f"Investigation {investigation_id} not found")
    if current.status is not InvestigationStatus.AWAITING_APPROVAL:
        raise ConflictError(
            f"Investigation {investigation_id} is not awaiting approval (status {current.status.value})"
        )
    inv = service.decide(
        investigation_id,
        body.decision,
        body.analyst,
        notes=body.notes,
        final_action=body.final_action,
    )
    log.info(
        "decision recorded",
        extra={
            "investigation_id": investigation_id,
            "decision": body.decision.value,
            "status": inv.status.value,
        },
    )
    return public_investigation(inv)


@router.get(
    "/{investigation_id}/report",
    response_class=Response,
    summary="Markdown report of a completed investigation (download)",
    responses={200: {"content": {"text/markdown": {}}}, 404: {"model": ErrorResponse}},
)
def get_report(
    investigation_id: InvId,
    settings: SettingsDep,
    inv_repo: InvRepoDep,
    txn_repo: TxnRepoDep,
    inline: bool = False,
) -> Response:
    inv = inv_repo.get(investigation_id)
    if inv is None:
        raise NotFoundError(f"Investigation {investigation_id} not found")
    if inv.status is not InvestigationStatus.COMPLETED:
        raise NotFoundError(
            f"Report not available: investigation {investigation_id} is {inv.status.value}, not completed"
        )
    markdown = load_report_markdown(inv, settings.reports_dir, txn_repo)
    disposition = "inline" if inline else "attachment"
    return Response(
        content=markdown,
        media_type="text/markdown; charset=utf-8",
        headers={
            # The file name is the server-generated id (validated by the path regex): no user-controlled paths.
            "Content-Disposition": f'{disposition}; filename="{investigation_id}.md"',
            "X-Content-Type-Options": "nosniff",
        },
    )
