"""Thin, typed httpx client for the Fraud Intelligence REST API (ARCHITECTURE.md section 4.7).

This is the **only** module of the UI that talks to the API. It runs server-side inside the Streamlit
process, so the API key never reaches the browser:

* the key is read from settings / environment (``FRAUDINTEL_API_KEY``) and sent only in the
  ``X-API-Key`` header - never in a URL, never logged, never shown (``repr`` hides it);
* every failure is raised as :class:`ApiError` with a user-facing ``message`` so pages can render
  a friendly error instead of a stack trace (API down, auth misconfigured, component unavailable).

Responses are returned as plain JSON dictionaries; the ``TypedDict`` aliases below document the
shapes the pages rely on.
"""

from __future__ import annotations

import ipaddress
import os
import re
from typing import Any, Literal, NotRequired, TypedDict

import httpx

__all__ = [
    "DECISIONS",
    "INVESTIGATION_ID_RE",
    "INVESTIGATION_STATUSES",
    "RECOMMENDED_ACTIONS",
    "RISK_BANDS",
    "TRANSACTION_ID_RE",
    "ApiClient",
    "ApiError",
    "StartResult",
    "get_client",
    "insecure_key_target",
]

DEFAULT_BASE_URL = "http://127.0.0.1:8000/api/v1"
DEFAULT_TIMEOUT_S = 30.0
HEALTH_TIMEOUT_S = 3.0
API_KEY_HEADER = "X-API-Key"

TRANSACTION_ID_RE = re.compile(r"^TXN-[0-9]{8}$")
INVESTIGATION_ID_RE = re.compile(r"^INV-[0-9a-f]{12}$")
ANALYST_RE = re.compile(r"^[A-Za-z0-9 ._@-]{1,64}$")
REJECT_NOTES_MIN_LENGTH = 5
POLICY_QUERY_MIN, POLICY_QUERY_MAX = 3, 500
MAX_PAGE_LIMIT = 500
LOOPBACK_HOSTS = frozenset({"localhost"})
INSECURE_TRANSPORT_CODE = "insecure_transport"

RISK_BANDS = ("high", "medium", "low")
INVESTIGATION_STATUSES = ("running", "awaiting_approval", "completed", "failed")
DECISIONS = ("approve", "reject", "override")
RECOMMENDED_ACTIONS = (
    "clear",
    "monitor",
    "step_up_auth",
    "block_card_and_contact_customer",
    "escalate_to_compliance",
)

JSON = dict[str, Any]


# ----------------------------------------------------------------------------- response shapes


class TransactionList(TypedDict):
    items: list[JSON]
    total: int
    limit: int
    offset: int


class TransactionDetail(TypedDict):
    transaction: JSON
    score: JSON | None
    history: JSON
    investigations: list[JSON]


class InvestigationList(TypedDict):
    items: list[JSON]
    total: int
    limit: NotRequired[int]
    offset: NotRequired[int]


class PolicySearch(TypedDict):
    query: str
    results: list[JSON]
    retrieval_mode: str | None


class StartResult(TypedDict):
    investigation: JSON
    created: bool
    """``False`` when an active investigation already existed (API 409) and was returned instead."""


# ----------------------------------------------------------------------------- errors


class ApiError(Exception):
    """Any API failure, with a message that is safe to show to the user (never contains the key)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
        detail: Any = None,
        investigation_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.detail = detail
        self.investigation_id = investigation_id

    @property
    def unreachable(self) -> bool:
        """True if the API could not be contacted at all (connection refused, DNS, timeout)."""
        return self.status_code is None and not self.insecure

    @property
    def insecure(self) -> bool:
        """True when the client refused to send the API key over an insecure transport."""
        return self.code == INSECURE_TRANSPORT_CODE

    @property
    def unavailable(self) -> bool:
        """True for 503: a backend component (e.g. the model) is not ready."""
        return self.status_code == 503


def _format_validation(detail: Any) -> str:
    if isinstance(detail, list):
        parts = []
        for err in detail[:5]:
            if isinstance(err, dict):
                loc = ".".join(str(p) for p in err.get("loc", []) if p not in ("body", "query", "path"))
                msg = str(err.get("msg", "invalid value"))
                parts.append(f"{loc}: {msg}" if loc else msg)
        if parts:
            return "; ".join(parts)
    return str(detail) if detail else "invalid request"


def _error_from_response(response: httpx.Response) -> ApiError:
    status = response.status_code
    detail: Any = None
    code: str | None = None
    inv_id: str | None = None
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        detail = body.get("detail")
        code = body.get("code")
        raw_inv = body.get("investigation_id")
        if isinstance(raw_inv, str) and INVESTIGATION_ID_RE.fullmatch(raw_inv):
            inv_id = raw_inv
    text = detail if isinstance(detail, str) and detail else None

    if status == 401:
        message = (
            "The UI is not configured with an API key. Set FRAUDINTEL_API_KEY in .env and restart the UI."
        )
    elif status == 403:
        message = (
            "The API rejected the UI's API key. Make sure the UI and the API use the same FRAUDINTEL_API_KEY."
        )
    elif status == 404:
        message = text or "Not found."
    elif status == 409:
        message = text or "The request conflicts with the current state."
    elif status == 422:
        message = f"Invalid request: {_format_validation(detail)}"
    elif status == 503:
        message = "A backend component is unavailable" + (f": {text}" if text else ".")
    elif status >= 500:
        message = "The API reported an internal error. Check the API logs for details."
    else:
        message = text or f"Unexpected API response (HTTP {status})."
    return ApiError(message, status_code=status, code=code, detail=detail, investigation_id=inv_id)


# ----------------------------------------------------------------------------- transport security


def _is_loopback(host: str) -> bool:
    host = host.strip("[]").lower().rstrip(".")
    if host in LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def insecure_key_target(base_url: str) -> str | None:
    """Why sending the API key to ``base_url`` would be unsafe, or ``None`` if it is fine.

    ``https`` is allowed to any host; plain ``http`` only to a loopback host (127.0.0.0/8, ::1, localhost),
    so the key never crosses a network in clear text. Any other scheme is refused."""
    try:
        url = httpx.URL(base_url)
    except (httpx.InvalidURL, TypeError, ValueError):
        return "the API base URL is not a valid URL"
    scheme = url.scheme.lower()
    if scheme == "https":
        return None
    if scheme == "http":
        if url.host and _is_loopback(url.host):
            return None
        return (
            f"the API base URL uses plain http to a non-local host ({url.host or 'unknown'}); "
            "use https, or http only to 127.0.0.1 / localhost / ::1"
        )
    return f"the API base URL scheme {scheme or '(none)'!r} is not http or https"


# ----------------------------------------------------------------------------- client


class ApiClient:
    """Server-side client. Create one per Streamlit run via :func:`get_client` (cheap; no caching)."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        api_key: str | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT_S,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key or None
        self._timeout = timeout
        self._transport = transport

    def __repr__(self) -> str:  # never include the key
        return f"ApiClient(base_url={self.base_url!r}, api_key_configured={self.has_api_key})"

    @property
    def has_api_key(self) -> bool:
        return self._api_key is not None

    @property
    def key_transport_problem(self) -> str | None:
        """Why the key would be refused for this base URL (``None`` when it can be sent)."""
        return None if self._transport is not None else insecure_key_target(self.base_url)

    # -- plumbing ------------------------------------------------------------------------------

    def _check_key_transport(self) -> None:
        """Refuse to send the key in clear text over a network (raises :class:`ApiError`, no request sent).

        Skipped when a custom ``transport`` was injected (tests / in-process ASGI apps): no network is
        involved then. :func:`get_client` never injects one."""
        problem = self.key_transport_problem
        if problem:
            raise ApiError(
                f"Refusing to send the API key: {problem}. "
                "Fix FRAUDINTEL_API_BASE_URL in .env and restart the UI.",
                code=INSECURE_TRANSPORT_CODE,
            )

    def _http(self, timeout: float | None = None) -> httpx.Client:
        return httpx.Client(
            base_url=self.base_url,
            timeout=timeout or self._timeout,
            transport=self._transport,
            headers={"Accept": "application/json", "User-Agent": "fraudintel-ui"},
            follow_redirects=False,
            # Ignore HTTP(S)_PROXY / NO_PROXY / SSL_CERT_* / .netrc from the environment: the key must go
            # straight to the configured API, never through an ambient proxy.
            trust_env=False,
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        auth: bool = True,
        timeout: float | None = None,
    ) -> httpx.Response:
        headers: dict[str, str] = {}
        if auth and self._api_key:
            self._check_key_transport()
            headers[API_KEY_HEADER] = self._api_key
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        for key, value in list(clean_params.items()):
            if isinstance(value, bool):
                clean_params[key] = "true" if value else "false"
        try:
            with self._http(timeout) as http:
                response = http.request(method, path, params=clean_params, json=json, headers=headers)
        except httpx.TimeoutException as exc:
            raise ApiError(
                f"The API at {self.base_url} did not respond in time. It may be busy; try again."
            ) from exc
        except httpx.HTTPError as exc:
            raise ApiError(
                f"Cannot reach the Fraud Intelligence API at {self.base_url}. "
                "Start it with scripts/run_api.sh (or 'make api') and reload this page."
            ) from exc
        if response.status_code >= 400:
            raise _error_from_response(response)
        return response

    def _json(self, method: str, path: str, **kwargs: Any) -> Any:
        response = self._request(method, path, **kwargs)
        try:
            return response.json()
        except ValueError as exc:
            raise ApiError("The API returned an invalid (non-JSON) response.") from exc

    # -- health --------------------------------------------------------------------------------

    def health(self) -> JSON:
        return self._json("GET", "/health", auth=False, timeout=HEALTH_TIMEOUT_S)

    # -- transactions --------------------------------------------------------------------------

    def list_transactions(
        self,
        *,
        flagged: bool | None = None,
        risk_band: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> TransactionList:
        if risk_band is not None and risk_band not in RISK_BANDS:
            raise ApiError(f"Unknown risk band {risk_band!r}.")
        limit = max(1, min(int(limit), MAX_PAGE_LIMIT))
        params = {"flagged": flagged, "risk_band": risk_band, "limit": limit, "offset": max(0, int(offset))}
        return self._json("GET", "/transactions", params=params)

    def get_transaction(self, transaction_id: str) -> TransactionDetail:
        return self._json("GET", f"/transactions/{_txn_id(transaction_id)}")

    def score_transaction(self, transaction_id: str) -> JSON:
        return self._json("POST", f"/transactions/{_txn_id(transaction_id)}/score")

    # -- model ---------------------------------------------------------------------------------

    def model_metrics(self, version: str | None = None) -> JSON:
        if version is not None and not re.fullmatch(r"v[0-9]{1,6}", version):
            raise ApiError(f"Invalid model version {version!r}.")
        return self._json("GET", "/model/metrics", params={"version": version})

    def model_versions(self) -> JSON:
        return self._json("GET", "/model/versions")

    # -- policies ------------------------------------------------------------------------------

    def list_policies(self) -> list[JSON]:
        return list(self._json("GET", "/policies").get("documents", []))

    def search_policies(self, query: str, k: int = 4) -> PolicySearch:
        q = (query or "").strip()
        if not POLICY_QUERY_MIN <= len(q) <= POLICY_QUERY_MAX:
            raise ApiError(
                f"Search text must be between {POLICY_QUERY_MIN} and {POLICY_QUERY_MAX} characters."
            )
        k = max(1, min(int(k), 10))
        return self._json("GET", "/policies/search", params={"q": q, "k": k})

    # -- investigations ------------------------------------------------------------------------

    def start_investigation(self, transaction_id: str) -> StartResult:
        """Start an investigation (API answers 202 and runs it in the background).

        If one is already active for the transaction (409), the existing investigation is fetched and
        returned with ``created=False`` instead of raising.
        """
        try:
            inv = self._json("POST", "/investigations", json={"transaction_id": _txn_id(transaction_id)})
            return StartResult(investigation=inv, created=True)
        except ApiError as err:
            if err.status_code == 409 and err.investigation_id:
                return StartResult(investigation=self.get_investigation(err.investigation_id), created=False)
            raise

    def get_investigation(self, investigation_id: str) -> JSON:
        return self._json("GET", f"/investigations/{_inv_id(investigation_id)}")

    def list_investigations(
        self, *, status: str | None = None, limit: int = 50, offset: int = 0
    ) -> InvestigationList:
        if status is not None and status not in INVESTIGATION_STATUSES:
            raise ApiError(f"Unknown investigation status {status!r}.")
        params = {"status": status, "limit": max(1, min(int(limit), 500)), "offset": max(0, int(offset))}
        return self._json("GET", "/investigations", params=params)

    def decide(
        self,
        investigation_id: str,
        *,
        decision: Literal["approve", "reject", "override"],
        analyst: str,
        notes: str = "",
        final_action: str | None = None,
    ) -> JSON:
        """Record the analyst decision. Validates the same rules as the API before sending."""
        validate_decision(decision, analyst, notes, final_action)
        body: JSON = {"decision": decision, "analyst": analyst.strip(), "notes": notes.strip()}
        if decision == "override":
            body["final_action"] = final_action
        return self._json("POST", f"/investigations/{_inv_id(investigation_id)}/decision", json=body)

    def get_report(self, investigation_id: str) -> str:
        response = self._request(
            "GET", f"/investigations/{_inv_id(investigation_id)}/report", params={"inline": True}
        )
        return response.text

    def audit(self, investigation_id: str | None = None, limit: int = 200) -> list[JSON]:
        params = {
            "investigation_id": _inv_id(investigation_id) if investigation_id else None,
            "limit": max(1, min(int(limit), 1000)),
        }
        return list(self._json("GET", "/audit", params=params).get("items", []))


# ----------------------------------------------------------------------------- validation helpers


def _txn_id(value: str) -> str:
    value = (value or "").strip()
    if not TRANSACTION_ID_RE.fullmatch(value):
        raise ApiError(f"Invalid transaction id {value!r} (expected TXN- followed by 8 digits).")
    return value


def _inv_id(value: str) -> str:
    value = (value or "").strip()
    if not INVESTIGATION_ID_RE.fullmatch(value):
        raise ApiError(f"Invalid investigation id {value!r} (expected INV- followed by 12 hex characters).")
    return value


def validate_decision(decision: str, analyst: str, notes: str, final_action: str | None) -> None:
    """Client-side mirror of the API's ``DecisionRequest`` rules; raises :class:`ApiError` (no request sent)."""
    if decision not in DECISIONS:
        raise ApiError(f"Unknown decision {decision!r}.")
    if not ANALYST_RE.fullmatch((analyst or "").strip()):
        raise ApiError("Analyst name is required (1-64 characters: letters, digits, spaces and . _ @ -).")
    if len(notes or "") > 2000:
        raise ApiError("Notes must be at most 2000 characters.")
    if decision == "reject" and len((notes or "").strip()) < REJECT_NOTES_MIN_LENGTH:
        raise ApiError(f"Rejecting requires notes of at least {REJECT_NOTES_MIN_LENGTH} characters.")
    if decision == "override":
        if final_action not in RECOMMENDED_ACTIONS:
            raise ApiError("Override requires choosing a final action.")
    elif final_action is not None:
        raise ApiError("A final action can only be chosen for an override.")


# ----------------------------------------------------------------------------- factory


def _settings_values() -> tuple[str, str | None, float]:
    """Base URL, API key and timeout from ``fraudintel.config`` (``.env`` aware), else the environment."""
    try:
        from fraudintel.config import get_settings

        settings = get_settings()
        return settings.api_base_url, settings.api_key_value, float(settings.ui_request_timeout_s)
    except Exception:  # settings unavailable/invalid: fall back to plain environment variables
        key = os.environ.get("FRAUDINTEL_API_KEY", "").strip() or None
        return os.environ.get("FRAUDINTEL_API_BASE_URL", DEFAULT_BASE_URL), key, DEFAULT_TIMEOUT_S


def get_client() -> ApiClient:
    """Client configured from settings. Tests monkeypatch this function to inject a mock transport."""
    base_url, api_key, timeout = _settings_values()
    return ApiClient(base_url, api_key, timeout=timeout)
