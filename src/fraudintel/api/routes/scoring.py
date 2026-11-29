"""Scoring: score a stored transaction (persisted) or an ad-hoc payload (not persisted)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path

from fraudintel.api.deps import get_scorer
from fraudintel.domain.scoring import ScoreResult
from fraudintel.domain.transaction import TRANSACTION_ID_PATTERN, Transaction

router = APIRouter(tags=["scoring"])

ScorerDep = Annotated[Any, Depends(get_scorer)]


@router.post(
    "/transactions/{transaction_id}/score",
    response_model=ScoreResult,
    summary="Score a stored transaction with the current model (result persisted)",
)
def score_stored(
    transaction_id: Annotated[str, Path(pattern=TRANSACTION_ID_PATTERN)],
    scorer: ScorerDep,
) -> ScoreResult:
    return scorer.score_by_id(transaction_id, persist=True)


@router.post(
    "/score",
    response_model=ScoreResult,
    summary="Score an ad-hoc transaction payload (labels ignored, not persisted)",
)
def score_adhoc(txn: Transaction, scorer: ScorerDep) -> ScoreResult:
    unlabeled = txn.model_copy(update={"is_fraud": None, "fraud_pattern": None})
    return scorer.score_transaction(unlabeled, persist=False)
