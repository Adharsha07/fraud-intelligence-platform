"""Shared layout, formatting and safe-rendering helpers for the Streamlit pages (no API calls here
except through the client passed in)."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import altair as alt
import pandas as pd
import streamlit as st

from ui.api_client import ApiClient, ApiError

APP_TITLE = "Fraud Intelligence Platform"

RISK_COLORS = {"high": "red", "medium": "orange", "low": "green"}
STATUS_COLORS = {"running": "blue", "awaiting_approval": "orange", "completed": "green", "failed": "red"}
STATUS_LABELS = {
    "running": "Running",
    "awaiting_approval": "Awaiting approval",
    "completed": "Completed",
    "failed": "Failed",
}
ACTION_LABELS = {
    "clear": "Clear (no action)",
    "monitor": "Monitor",
    "step_up_auth": "Step-up authentication",
    "block_card_and_contact_customer": "Block card and contact customer",
    "escalate_to_compliance": "Escalate to compliance (SAR review)",
}
DECISION_LABELS = {"approve": "Approved", "reject": "Rejected", "override": "Overridden"}

# Colour-blind-safe diverging pair (risk-increasing vs risk-decreasing), readable on light and dark themes.
_UP_COLOR = "#D55E00"
_DOWN_COLOR = "#0072B2"

# Static, trusted CSS only (never interpolate API/LLM content into unsafe HTML).
_CSS = """
<style>
.block-container {padding-top: 2.2rem; max-width: 1400px;}
div[data-testid="stMetricValue"] {font-size: 1.6rem;}
</style>
"""


# ----------------------------------------------------------------------------- page scaffold


def setup_page(title: str, icon: str = ":material/shield:") -> None:
    """Page config + static CSS. Must be the first Streamlit call of each page."""
    st.set_page_config(page_title=f"{title} | {APP_TITLE}", page_icon=icon, layout="wide")
    st.markdown(_CSS, unsafe_allow_html=True)


def sidebar_status(client: ApiClient) -> dict[str, Any] | None:
    """API / component status in the sidebar. Never shows the API key (only whether one is set)."""
    with st.sidebar:
        st.markdown(f"**{APP_TITLE}**")
        st.caption("Investigator console - synthetic data only")
        try:
            health = client.health()
        except ApiError as err:
            st.error("API unreachable", icon=":material/cloud_off:")
            st.caption(err.message)
            return None
        st.success("API connected", icon=":material/cloud_done:")
        model_version = health.get("model_version") or "none"
        llm = health.get("llm") or {}
        policy_index = health.get("policy_index") or {}
        llm_label = llm.get("provider") or "unknown"
        if not llm.get("available"):
            llm_label += " (unavailable - template fallback)"
        st.caption(
            f"Model: **{model_version}**  \n"
            f"LLM: **{llm_label}**  \n"
            f"Policy index: **{int(policy_index.get('chunks') or 0)} chunks**  \n"
            f"API version: {health.get('version', '?')}"
        )
        if not client.has_api_key:
            st.warning("No API key configured (FRAUDINTEL_API_KEY).", icon=":material/key_off:")
        elif client.key_transport_problem:
            st.error(f"API key not sent: {client.key_transport_problem}.", icon=":material/lock_open:")
        return health


def show_error(err: ApiError, *, what: str = "") -> None:
    """Friendly, actionable error box (no stack traces)."""
    prefix = f"{what}: " if what else ""
    if err.insecure:
        st.error(prefix + err.message, icon=":material/lock_open:")
    elif err.unreachable:
        st.error(prefix + err.message, icon=":material/cloud_off:")
    elif err.unavailable:
        st.warning(prefix + err.message, icon=":material/build:")
    else:
        st.error(prefix + err.message, icon=":material/error:")


# ----------------------------------------------------------------------------- formatting


def fmt_amount(amount: Any, currency: str | None = None) -> str:
    try:
        value = Decimal(str(amount))
    except (InvalidOperation, ValueError):
        return str(amount)
    text = f"{value:,.2f}"
    return f"{text} {currency}" if currency else text


def fmt_prob(probability: Any) -> str:
    if probability is None:
        return "not scored"
    try:
        return f"{float(probability) * 100:.1f}%"
    except (TypeError, ValueError):
        return "n/a"


def fmt_ts(value: Any) -> str:
    if not value:
        return "-"
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    return dt.strftime("%Y-%m-%d %H:%M UTC")


def fmt_label(value: Any) -> str:
    return str(value or "-").replace("_", " ").capitalize()


def action_label(action: str | None) -> str:
    return ACTION_LABELS.get(action or "", fmt_label(action))


def risk_badge(band: str | None) -> None:
    if not band:
        st.badge("Not scored", color="gray")
        return
    st.badge(f"{band.upper()} RISK", color=RISK_COLORS.get(band, "gray"), icon=":material/warning:")  # type: ignore[arg-type]


def status_badge(status: str | None) -> None:
    st.badge(
        STATUS_LABELS.get(status or "", fmt_label(status)), color=STATUS_COLORS.get(status or "", "gray")
    )  # type: ignore[arg-type]


# ----------------------------------------------------------------------------- safe markdown

_IMAGE_INLINE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_IMAGE_REF = re.compile(r"!\[([^\]]*)\]\[[^\]]*\]")
_LINK_INLINE = re.compile(r"(?<!!)\[([^\]]+)\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_LINK_DEF = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*\S+.*$", re.MULTILINE)
_HTML_TAG = re.compile(r"<(/?[A-Za-z!][^>]*)>")


def safe_markdown_text(text: str | None) -> str:
    """Neutralise untrusted (LLM / policy / report) markdown before ``st.markdown`` (which already
    escapes raw HTML because ``unsafe_allow_html`` is never used for it):

    * images are removed (no automatic requests to attacker-chosen URLs);
    * links become plain text ``label (url)`` so the target is always visible;
    * link reference definitions are dropped, HTML-looking tags are shown literally;
    * ``$`` is escaped so currency amounts are not rendered as LaTeX.
    """
    if not text:
        return ""
    out = _IMAGE_INLINE.sub(
        lambda m: f"[image removed: {m.group(1)}]" if m.group(1) else "[image removed]", text
    )
    out = _IMAGE_REF.sub(lambda m: f"[image removed: {m.group(1)}]" if m.group(1) else "[image removed]", out)
    out = _LINK_INLINE.sub(lambda m: f"{m.group(1)} (`{m.group(2)}`)", out)
    out = _LINK_DEF.sub("", out)
    out = _HTML_TAG.sub(lambda m: f"&lt;{m.group(1)}&gt;", out)
    return out.replace("$", r"\$")


def render_untrusted_markdown(text: str | None) -> None:
    st.markdown(safe_markdown_text(text), unsafe_allow_html=False)


# ----------------------------------------------------------------------------- charts


def shap_frame(contributions: list[dict[str, Any]]) -> pd.DataFrame:
    rows = [
        {
            "feature": str(c.get("feature", "?")),
            "contribution": float(c.get("contribution", 0.0)),
            "value": c.get("value"),
            "description": str(c.get("description", "")),
        }
        for c in contributions or []
    ]
    frame = pd.DataFrame(rows, columns=["feature", "contribution", "value", "description"])
    if frame.empty:
        return frame
    frame["direction"] = ["Increases risk" if v > 0 else "Decreases risk" for v in frame["contribution"]]
    frame["abs"] = frame["contribution"].abs()
    return frame.sort_values("abs", ascending=False).reset_index(drop=True)


def shap_chart(contributions: list[dict[str, Any]]) -> alt.Chart | None:
    """Horizontal diverging bar chart of SHAP contributions (log-odds), largest first."""
    frame = shap_frame(contributions)
    if frame.empty:
        return None
    order = list(frame["feature"])
    return (
        alt.Chart(frame)
        .mark_bar(cornerRadius=3)
        .encode(
            x=alt.X("contribution:Q", title="SHAP contribution (log-odds)"),
            y=alt.Y("feature:N", sort=order, title=None),
            color=alt.Color(
                "direction:N",
                scale=alt.Scale(domain=["Increases risk", "Decreases risk"], range=[_UP_COLOR, _DOWN_COLOR]),
                legend=alt.Legend(title=None, orient="bottom"),
            ),
            tooltip=[
                alt.Tooltip("feature:N", title="Feature"),
                alt.Tooltip("contribution:Q", title="Contribution", format="+.3f"),
                alt.Tooltip("value:Q", title="Value", format=",.3f"),
                alt.Tooltip("description:N", title="Explanation"),
            ],
        )
        .properties(height=max(160, 42 * len(frame)))
    )


def horizontal_bar(frame: pd.DataFrame, x: str, y: str, x_title: str, color: str = _DOWN_COLOR) -> alt.Chart:
    order = list(frame.sort_values(x, ascending=False)[y])
    return (
        alt.Chart(frame)
        .mark_bar(cornerRadius=3, color=color)
        .encode(
            x=alt.X(f"{x}:Q", title=x_title),
            y=alt.Y(f"{y}:N", sort=order, title=None),
            tooltip=[alt.Tooltip(f"{y}:N"), alt.Tooltip(f"{x}:Q", format=",.4f")],
        )
        .properties(height=max(160, 26 * len(frame)))
    )
