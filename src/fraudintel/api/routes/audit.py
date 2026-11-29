"""Append-only audit log of investigation events."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from fraudintel.api.deps import get_inv_repo
from fraudintel.api.schemas import AuditList
from fraudintel.domain.investigation import INVESTIGATION_ID_PATTERN
from fraudintel.storage.investigations_repo import InvestigationsRepo

router = APIRouter(tags=["audit"])


@router.get("/audit", response_model=AuditList, summary="Audit entries (chronological, most recent `limit`)")
def audit_log(
    repo: Annotated[InvestigationsRepo, Depends(get_inv_repo)],
    investigation_id: Annotated[str | None, Query(pattern=INVESTIGATION_ID_PATTERN)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> AuditList:
    return AuditList(items=repo.audit(investigation_id, limit=limit))
