"""``GET /health`` (unauthenticated): liveness plus component availability. Never exposes secrets."""

from __future__ import annotations

from fastapi import APIRouter

from fraudintel import __version__
from fraudintel.api.deps import ServicesDep
from fraudintel.api.schemas import EmbedderStatus, HealthResponse, LLMStatus, PolicyIndexStatus

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse, summary="Liveness and component status")
def health(services: ServicesDep) -> HealthResponse:
    return HealthResponse(
        version=__version__,
        model_version=services.current_model_version(),
        llm=LLMStatus(**services.llm_status()),
        embedder=EmbedderStatus(**services.embedder_status()),
        policy_index=PolicyIndexStatus(**services.policy_index_status()),
    )
