"""FastAPI application factory (ARCHITECTURE.md sections 4.7, 7; ADR-009, ADR-010).

Run with ``scripts/run_api.sh`` (uvicorn bound to 127.0.0.1). The app:

* refuses to start without a real API key (unset, or the ``.env.example`` placeholder ``change-me``);
* requires ``X-API-Key`` on every endpoint except ``GET /api/v1/health`` and the OpenAPI docs;
* has no CORS middleware (the Streamlit UI calls the API server-side, never from a browser);
* caps request bodies at ``MAX_BODY_BYTES`` (413) and logs one line per request with a request id;
* adds ``nosniff`` / ``DENY`` / ``no-referrer`` / ``no-store`` headers to every ``/api/v1`` response;
* marks investigations left ``running`` by a previous process as ``failed`` at startup.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import anyio.to_thread
from fastapi import Depends, FastAPI
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from fraudintel import __version__
from fraudintel.api.deps import ServiceContainer, require_api_key
from fraudintel.api.errors import install_exception_handlers
from fraudintel.api.routes import audit, health, investigations, model, policies, scoring, transactions
from fraudintel.config import Settings, get_settings
from fraudintel.errors import ConfigurationError
from fraudintel.logging_setup import configure_logging
from fraudintel.storage.db import init_db

__all__ = [
    "API_PREFIX",
    "MAX_BODY_BYTES",
    "PLACEHOLDER_API_KEYS",
    "SECURITY_HEADERS",
    "app",
    "check_api_key",
    "create_app",
]

log = logging.getLogger("fraudintel.api")

API_PREFIX = "/api/v1"
MAX_BODY_BYTES = 10 * 1024 * 1024
"""Hard request-body cap (5000 ingest records of ~2 KB each)."""
PLACEHOLDER_API_KEYS = frozenset(
    {"change-me", "changeme", "change_me", "your-api-key", "placeholder", "secret"}
)
MIN_RECOMMENDED_KEY_LENGTH = 16
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def check_api_key(settings: Settings) -> None:
    """Refuse to start with no key or a placeholder key; warn on a short key (outside tests)."""
    key = settings.api_key_value
    if not key:
        raise ConfigurationError(
            "FRAUDINTEL_API_KEY is not set. Run scripts/setup.sh (writes a random key to .env) "
            "or export FRAUDINTEL_API_KEY before starting the API."
        )
    if key.strip().lower() in PLACEHOLDER_API_KEYS:
        raise ConfigurationError(
            "FRAUDINTEL_API_KEY is still the placeholder from .env.example. Generate a real key, e.g. "
            "python -c 'import secrets; print(secrets.token_urlsafe(32))', and put it in .env."
        )
    if len(key) < MIN_RECOMMENDED_KEY_LENGTH and not settings.is_test:
        log.warning(
            "FRAUDINTEL_API_KEY is short; use at least %d random characters", MIN_RECOMMENDED_KEY_LENGTH
        )


# ----------------------------------------------------------------------------- middleware


class BodySizeLimitMiddleware:
    """Rejects bodies over ``max_bytes`` with 413.

    * ``Content-Length`` present: rejected up front if too large; otherwise passed through (the server
      enforces that the body matches the declared length).
    * No ``Content-Length`` (chunked): the body is buffered up to ``max_bytes`` *before* the app runs and
      rejected with 413 as soon as it exceeds the cap. (Raising from inside the app's ``receive`` does not
      work: FastAPI converts body-read errors into a 400.)
    """

    def __init__(self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        content_length: int | None = None
        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    content_length = int(value)
                except ValueError:
                    content_length = None
                break
        if content_length is not None:
            if content_length > self.max_bytes:
                await self._reject(send)
                return
            await self.app(scope, receive, send)
            return
        if scope.get("method", "GET") in {"GET", "HEAD", "OPTIONS", "DELETE"}:
            await self.app(scope, receive, send)
            return

        chunks: list[bytes] = []
        received = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            body = message.get("body", b"")
            received += len(body)
            if received > self.max_bytes:
                await self._reject(send)
                return
            chunks.append(body)
            if not message.get("more_body", False):
                break

        replayed = False

        async def replay_receive() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": b"".join(chunks), "more_body": False}
            return await receive()

        await self.app(scope, replay_receive, send)

    @staticmethod
    async def _reject(send: Send) -> None:
        body = json.dumps({"detail": "Request body too large", "code": "payload_too_large"}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


class RequestLogMiddleware:
    """Echoes/generates ``X-Request-ID`` and logs method, path, status and latency (never headers/bodies)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = dict(scope.get("headers", [])).get(b"x-request-id", b"").decode("latin-1")
        request_id = incoming if _REQUEST_ID_RE.fullmatch(incoming) else uuid.uuid4().hex
        status_holder: dict[str, int] = {"status": 500}
        start = time.perf_counter()

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                headers = list(message.get("headers", []))
                headers.append((b"x-request-id", request_id.encode()))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            log.info(
                "request",
                extra={
                    "request_id": request_id,
                    "method": scope.get("method"),
                    "path": scope.get("path"),
                    "status": status_holder["status"],
                    "ms": round((time.perf_counter() - start) * 1000, 1),
                },
            )


SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
    (b"cache-control", b"no-store"),
)


class SecurityHeadersMiddleware:
    """Adds basic hardening headers to every ``/api/v1`` response (headers already set are kept)."""

    def __init__(self, app: ASGIApp, prefix: str = API_PREFIX) -> None:
        self.app = app
        self.prefix = prefix

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or not (path == self.prefix or path.startswith(self.prefix + "/")):
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {name.lower() for name, _ in headers}
                headers.extend((n, v) for n, v in SECURITY_HEADERS if n not in present)
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


# ----------------------------------------------------------------------------- app


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. ``settings=None`` resolves ``get_settings()`` at startup (lifespan), not import."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        resolved = settings or get_settings()
        configure_logging(resolved)
        check_api_key(resolved)
        db = init_db(resolved)
        services = ServiceContainer(resolved, db)
        orphaned = services.mark_orphaned_investigations_failed()
        if orphaned:
            log.warning("marked interrupted investigations failed", extra={"count": orphaned})
        app.state.settings = resolved
        app.state.services = services
        log.info(
            "api started",
            extra={
                "version": __version__,
                "env": resolved.env,
                "model_version": services.current_model_version(),
            },
        )
        try:
            yield
        finally:
            # close() waits (bounded) for background investigations; keep the event loop free meanwhile.
            await anyio.to_thread.run_sync(services.close)
            app.state.services = None
            log.info("api stopped")

    app = FastAPI(
        title="Fraud Intelligence Platform API",
        version=__version__,
        description="Local, synthetic-data fraud scoring, policy RAG and human-in-the-loop investigations.",
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url=None,
        openapi_url="/openapi.json",
    )
    install_exception_handlers(app)

    auth: list[Any] = [Depends(require_api_key)]
    app.include_router(health.router, prefix=API_PREFIX)
    for router in (
        transactions.router,
        scoring.router,
        model.router,
        policies.router,
        investigations.router,
        audit.router,
    ):
        app.include_router(router, prefix=API_PREFIX, dependencies=auth)

    # Added last = outermost: request logging wraps security headers, which wrap the size limit
    # (so 413 rejections also carry the security headers).
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=MAX_BODY_BYTES)
    app.add_middleware(SecurityHeadersMiddleware, prefix=API_PREFIX)
    app.add_middleware(RequestLogMiddleware)
    return app


app = create_app()
