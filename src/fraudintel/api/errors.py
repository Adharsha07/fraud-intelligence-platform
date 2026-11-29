"""Central exception -> HTTP mapping (ARCHITECTURE.md sections 4.7 and 7.3).

Every error body is ``{"detail": str, "code": str}`` (409 on an already-active investigation also carries
``investigation_id``). Request validation errors keep FastAPI's default 422 shape (``detail`` is a list)
plus ``code="validation_error"``; the echoed ``input`` values are dropped so large or sensitive payloads are
never reflected. Unhandled exceptions return a generic 500: the stack trace is logged, never returned.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from fraudintel.errors import FraudIntelError, ProviderUnavailableError

__all__ = [
    "ComponentUnavailableError",
    "PayloadTooLargeError",
    "TooManyInvestigationsError",
    "error_body",
    "install_exception_handlers",
]

log = logging.getLogger(__name__)

# Context keys that may be returned to clients (everything else in ``exc.context`` stays server-side).
_PUBLIC_CONTEXT_KEYS = ("investigation_id",)

_HTTP_CODES: dict[int, str] = {
    400: "bad_request",
    401: "missing_api_key",
    403: "invalid_api_key",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "validation_error",
    500: "internal_error",
    503: "service_unavailable",
}


class ComponentUnavailableError(ProviderUnavailableError):
    """A backend component (scorer, retriever, investigation service, ingest) is not installed,
    failed to import, or could not be initialised. Returned as 503."""

    default_code = "component_unavailable"
    http_status = 503


class PayloadTooLargeError(FraudIntelError):
    """Request exceeds a size limit (e.g. more than ``ingest_max_records`` records). Returned as 413."""

    default_code = "payload_too_large"
    http_status = 413


class TooManyInvestigationsError(FraudIntelError):
    """Too many background investigations are already queued or running. Returned as 503; retry later."""

    default_code = "too_many_investigations"
    http_status = 503


def error_body(detail: str, code: str, **extra: Any) -> dict[str, Any]:
    return {"detail": detail, "code": code, **extra}


async def _fraudintel_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, FraudIntelError)
    status = int(getattr(exc, "http_status", 500) or 500)
    extra = {k: exc.context[k] for k in _PUBLIC_CONTEXT_KEYS if k in exc.context}
    if status >= 500:
        if status == 500:
            log.error("domain error", exc_info=exc, extra={"path": request.url.path, "error_code": exc.code})
            # 500-class domain errors (storage/config) may contain internals: keep the message generic.
            return JSONResponse(status_code=500, content=error_body("Internal server error", exc.code))
        log.warning(
            "service unavailable",
            extra={"path": request.url.path, "error_code": exc.code, "reason": exc.message},
        )
    return JSONResponse(status_code=status, content=error_body(exc.message, exc.code, **extra))


async def _http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    detail = exc.detail if isinstance(exc.detail, str) else "HTTP error"
    code = _HTTP_CODES.get(exc.status_code, "http_error")
    return JSONResponse(
        status_code=exc.status_code,
        content=error_body(detail, code),
        headers=getattr(exc, "headers", None),
    )


def _strip_inputs(errors: Any) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    for err in errors:
        item = {k: v for k, v in dict(err).items() if k not in {"input", "url"}}
        ctx = item.get("ctx")
        if isinstance(ctx, dict):
            item["ctx"] = {
                k: (v if isinstance(v, (str, int, float, bool)) else str(v)) for k, v in ctx.items()
            }
        cleaned.append(item)
    return cleaned


async def _validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    return JSONResponse(
        status_code=422,
        content={"detail": jsonable_encoder(_strip_inputs(exc.errors())), "code": "validation_error"},
    )


async def _unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    log.error("unhandled error", exc_info=exc, extra={"path": request.url.path, "method": request.method})
    return JSONResponse(status_code=500, content=error_body("Internal server error", "internal_error"))


def install_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(FraudIntelError, _fraudintel_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)
    app.add_exception_handler(Exception, _unhandled_error_handler)
