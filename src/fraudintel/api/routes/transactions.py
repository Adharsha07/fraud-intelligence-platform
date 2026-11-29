"""Transactions: ingest, flagged queue (paginated), detail with history."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query

from fraudintel.api.deps import (
    IngestFn,
    SettingsDep,
    get_ingest_fn,
    get_inv_repo,
    get_scores_repo,
    get_txn_repo,
)
from fraudintel.api.errors import PayloadTooLargeError
from fraudintel.api.presenters import summarize_history, to_ingest_report
from fraudintel.api.schemas import (
    IngestReportOut,
    IngestRequest,
    InvestigationRef,
    TransactionDetail,
    TransactionList,
    TransactionOut,
    TransactionSummary,
)
from fraudintel.domain.scoring import RiskBand
from fraudintel.domain.transaction import TRANSACTION_ID_PATTERN
from fraudintel.errors import NotFoundError
from fraudintel.storage.investigations_repo import InvestigationsRepo
from fraudintel.storage.scores_repo import ScoresRepo
from fraudintel.storage.transactions_repo import TransactionsRepo

router = APIRouter(prefix="/transactions", tags=["transactions"])

TxnId = Annotated[str, Path(pattern=TRANSACTION_ID_PATTERN, description="e.g. TXN-00000001")]
MAX_PAGE = 500


@router.post(
    "/ingest", response_model=IngestReportOut, summary="Validate and persist raw transaction records"
)
def ingest(
    body: IngestRequest,
    settings: SettingsDep,
    ingest_fn: Annotated[IngestFn, Depends(get_ingest_fn)],
) -> IngestReportOut:
    if len(body.records) > settings.ingest_max_records:
        raise PayloadTooLargeError(
            f"Too many records: {len(body.records)} > {settings.ingest_max_records} per request"
        )
    return to_ingest_report(ingest_fn(body.records))


@router.get("", response_model=TransactionList, summary="List transactions (flagged queue), probability desc")
def list_transactions(
    settings: SettingsDep,
    repo: Annotated[TransactionsRepo, Depends(get_txn_repo)],
    flagged: bool | None = None,
    risk_band: RiskBand | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
    offset: Annotated[int, Query(ge=0, le=10_000_000)] = 0,
) -> TransactionList:
    limit = min(limit, settings.api_max_page_limit)
    rows = repo.list(flagged=flagged, risk_band=risk_band, limit=limit, offset=offset)
    return TransactionList(
        items=[TransactionSummary.build(txn, score) for txn, score in rows],
        total=repo.count(flagged=flagged, risk_band=risk_band),
        limit=limit,
        offset=offset,
    )


@router.get("/{transaction_id}", response_model=TransactionDetail, summary="Transaction detail + history")
def get_transaction(
    transaction_id: TxnId,
    txn_repo: Annotated[TransactionsRepo, Depends(get_txn_repo)],
    scores_repo: Annotated[ScoresRepo, Depends(get_scores_repo)],
    inv_repo: Annotated[InvestigationsRepo, Depends(get_inv_repo)],
) -> TransactionDetail:
    txn = txn_repo.get(transaction_id)
    if txn is None:
        raise NotFoundError(f"Transaction {transaction_id} not found")
    history = txn_repo.history(txn.customer_id, before=txn.timestamp)
    return TransactionDetail(
        transaction=TransactionOut.from_transaction(txn),
        score=scores_repo.latest(transaction_id),
        history=summarize_history(txn, history),
        investigations=[
            InvestigationRef(
                investigation_id=inv.investigation_id, status=inv.status, updated_at=inv.updated_at
            )
            for inv in inv_repo.for_txn(transaction_id)
        ],
    )
