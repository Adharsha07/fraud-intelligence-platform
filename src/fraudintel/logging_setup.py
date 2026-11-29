"""Structured logging (ARCHITECTURE.md section 7.2).

``configure_logging()`` installs one stderr handler on the root logger with either

* ``text``: ``2026-01-01T00:00:00.000Z INFO fraudintel.x message key=value ...`` or
* ``json``: one JSON object per line (``ts``, ``level``, ``logger``, ``msg`` + extra fields).

Structured fields are passed with ``extra``: ``log.info("scored", extra={"txn_id": t, "ms": 3})``.

A redaction filter masks the configured API key wherever it appears, and masks the value of any
extra field whose name looks sensitive (``api_key``, ``x-api-key``, ``authorization``, ``password``,
``secret``, ``token``). Never log full prompts / LLM responses / ``.env`` contents - only lengths.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fraudintel.config import Settings

__all__ = ["REDACTED", "RedactingFilter", "configure_logging", "get_logger"]

REDACTED = "***REDACTED***"
_HANDLER_MARK = "_fraudintel_handler"
_SENSITIVE_KEY_PARTS = ("api_key", "apikey", "api-key", "authorization", "password", "secret", "token")

# Attributes present on every LogRecord; anything else came from ``extra``.
_STANDARD_ATTRS = frozenset(vars(logging.LogRecord("x", logging.INFO, "x", 0, "", None, None)).keys()) | {
    "message",
    "asctime",
    "taskName",
}


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def _extras(record: logging.LogRecord) -> dict[str, Any]:
    return {k: v for k, v in vars(record).items() if k not in _STANDARD_ATTRS and not k.startswith("_")}


class RedactingFilter(logging.Filter):
    """Masks secret values in messages/args/extras and values of sensitive-looking extra keys."""

    def __init__(self, secrets: list[str] | None = None) -> None:
        super().__init__()
        self._secrets = [s for s in (secrets or []) if s and len(s) >= 4]

    def _scrub(self, text: str) -> str:
        for secret in self._secrets:
            if secret in text:
                text = text.replace(secret, REDACTED)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        if self._secrets:
            try:
                rendered = record.getMessage()
            except Exception:
                rendered = str(record.msg)
            scrubbed = self._scrub(rendered)
            if scrubbed != rendered:
                record.msg, record.args = scrubbed, None
        for key, value in _extras(record).items():
            if _is_sensitive_key(key):
                setattr(record, key, REDACTED)
            elif self._secrets and isinstance(value, str):
                setattr(record, key, self._scrub(value))
        return True


def _ts(record: logging.LogRecord) -> str:
    return (
        datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    )


def _fmt_value(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str, ensure_ascii=False)
    if not text or any(c.isspace() for c in text) or '"' in text or "=" in text:
        return json.dumps(text, ensure_ascii=False)
    return text


class KeyValueFormatter(logging.Formatter):
    """``ts level logger msg key=value ...``"""

    def format(self, record: logging.LogRecord) -> str:
        parts = [_ts(record), record.levelname, record.name, record.getMessage()]
        parts.extend(f"{k}={_fmt_value(v)}" for k, v in sorted(_extras(record).items()))
        line = " ".join(parts)
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return line


class JsonFormatter(logging.Formatter):
    """One JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": _ts(record),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        payload.update(_extras(record))
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, ensure_ascii=False)


def configure_logging(
    settings: Settings | None = None,
    *,
    level: str | None = None,
    fmt: str | None = None,
    stream: Any = None,
) -> logging.Handler:
    """Configure the root logger once (idempotent: replaces the handler it installed before).

    ``settings`` defaults to ``get_settings()``; ``level``/``fmt`` override it. Returns the handler.
    """
    if settings is None:
        from fraudintel.config import get_settings

        settings = get_settings()
    level_name = (level or settings.log_level).upper()
    fmt_name = (fmt or settings.log_format).lower()

    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter() if fmt_name == "json" else KeyValueFormatter())
    secret = settings.api_key_value
    handler.addFilter(RedactingFilter([secret] if secret else []))
    setattr(handler, _HANDLER_MARK, True)

    root = logging.getLogger()
    for existing in list(root.handlers):
        if getattr(existing, _HANDLER_MARK, False):
            root.removeHandler(existing)
            existing.close()
    root.addHandler(handler)
    root.setLevel(level_name)
    # Keep chatty libraries quiet (httpx logs full URLs at INFO).
    for noisy in ("httpx", "httpcore", "urllib3", "numba", "matplotlib"):
        logging.getLogger(noisy).setLevel(max(logging.WARNING, logging.getLevelName(level_name)))
    return handler


def get_logger(name: str) -> logging.Logger:
    """Thin wrapper for symmetry; use ``get_logger(__name__)``."""
    return logging.getLogger(name)
