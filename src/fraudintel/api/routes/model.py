"""Model registry: metrics of the current (or a given) version and the version list."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from fraudintel.api.deps import get_registry
from fraudintel.api.schemas import ModelVersions
from fraudintel.domain.scoring import ModelMetrics
from fraudintel.errors import ModelNotTrainedError, NotFoundError

router = APIRouter(prefix="/model", tags=["model"])

RegistryDep = Annotated[Any, Depends(get_registry)]


@router.get("/metrics", response_model=ModelMetrics, summary="Metrics of the current model (or ?version=vN)")
def model_metrics(
    registry: RegistryDep,
    version: Annotated[str | None, Query(pattern=r"^v[0-9]{1,6}$")] = None,
) -> ModelMetrics:
    wanted = version or registry.current_version()
    if wanted is None:
        raise ModelNotTrainedError(
            "No trained model is available. Run 'python -m fraudintel.cli train' first."
        )
    for metrics in registry.list_versions():
        if metrics.model_version == wanted:
            return metrics
    raise NotFoundError(f"Model version {wanted} not found")


@router.get("/versions", response_model=ModelVersions, summary="All model versions and the current one")
def model_versions(registry: RegistryDep) -> ModelVersions:
    return ModelVersions(current=registry.current_version(), versions=list(registry.list_versions()))
