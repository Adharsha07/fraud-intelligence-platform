"""Policy documents and RAG search."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from fraudintel.api.deps import get_chunks_repo, get_retriever
from fraudintel.api.schemas import PolicyDocument, PolicyList, PolicySearchResponse
from fraudintel.storage.policy_chunks_repo import PolicyChunksRepo

router = APIRouter(prefix="/policies", tags=["policies"])


@router.get("", response_model=PolicyList, summary="Indexed policy documents")
def list_policies(repo: Annotated[PolicyChunksRepo, Depends(get_chunks_repo)]) -> PolicyList:
    return PolicyList(documents=[PolicyDocument(**row) for row in repo.list_sources()])


@router.get("/search", response_model=PolicySearchResponse, summary="Search policy chunks (vector or BM25)")
def search_policies(
    retriever: Annotated[Any, Depends(get_retriever)],
    q: Annotated[str, Query(min_length=3, max_length=500)],
    k: Annotated[int, Query(ge=1, le=10)] = 4,
) -> PolicySearchResponse:
    query = q.strip()
    results = list(retriever.search(query, k=k)) if len(query) >= 3 else []
    mode = results[0].retrieval_mode if results else None
    return PolicySearchResponse(query=query, results=results, retrieval_mode=mode)
