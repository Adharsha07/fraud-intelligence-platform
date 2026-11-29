"""Investigations: review the agent's findings, approve / reject / override, view and download the report."""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
for _p in (_ROOT, _ROOT / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from ui import api_client as api  # noqa: E402
from ui import components as ui  # noqa: E402

DETAIL_PAGE = "pages/1_Transaction_Detail.py"
STATUS_FILTERS = {
    "Awaiting approval": "awaiting_approval",
    "Running": "running",
    "Completed": "completed",
    "Failed": "failed",
    "All": None,
}
DECISION_OPTIONS = {
    "approve": "Approve recommendation",
    "reject": "Reject (clear the transaction)",
    "override": "Override with another action",
}

ui.setup_page("Investigations", ":material/policy:")
client = api.get_client()
ui.sidebar_status(client)

st.title("Investigations")
st.caption(
    "Every recommendation is produced by deterministic rules from the model score, customer history and "
    "policy evidence. Nothing is actioned until an analyst approves, rejects or overrides it."
)

# ----------------------------------------------------------------------------- pick an investigation
requested = st.query_params.get("inv") or st.session_state.get("selected_inv")
if requested and not api.INVESTIGATION_ID_RE.fullmatch(requested):
    requested = None

f1, f2 = st.columns([3, 2], vertical_alignment="bottom")
with f1:
    status_view = st.segmented_control(
        "Status",
        list(STATUS_FILTERS),
        default="All" if requested else "Awaiting approval",
        required=True,
        key="inv_status_view",
    )
try:
    listing = client.list_investigations(status=STATUS_FILTERS[status_view or "All"], limit=200)
except api.ApiError as err:
    ui.show_error(err, what="Could not load investigations")
    st.stop()

items = listing["items"]
by_id = {i["investigation_id"]: i for i in items}
options = list(by_id)
if requested and requested not in by_id:
    options.insert(0, requested)  # deep link to an investigation outside the current filter

if not options:
    st.info(
        "No investigations in this view. Start one from a transaction's detail page.",
        icon=":material/folder_off:",
    )
    st.page_link("app.py", label="Go to the flagged queue", icon=":material/inbox:")
    st.stop()


def _option_label(inv_id: str) -> str:
    inv = by_id.get(inv_id)
    if inv is None:
        return inv_id
    return f"{inv_id} · {inv.get('transaction_id')} · {ui.STATUS_LABELS.get(inv.get('status'), inv.get('status'))}"


with f2:
    chosen = st.selectbox(
        f"Investigation ({listing['total']:,} in view)",
        options,
        index=options.index(requested) if requested in options else 0,
        format_func=_option_label,
        key=f"inv_select_{status_view}",
    )

st.session_state["selected_inv"] = chosen
if st.query_params.get("inv") != chosen:
    st.query_params["inv"] = chosen


def _load(inv_id: str) -> dict | None:
    try:
        return client.get_investigation(inv_id)
    except api.ApiError as err:
        ui.show_error(err, what=f"Could not load {inv_id}")
        return None


# ----------------------------------------------------------------------------- sections


def render_header(inv: dict) -> None:
    h1, h2 = st.columns([4, 1], vertical_alignment="center")
    with h1:
        st.subheader(inv["investigation_id"])
        st.caption(f"Created {ui.fmt_ts(inv.get('created_at'))} · updated {ui.fmt_ts(inv.get('updated_at'))}")
    with h2:
        ui.status_badge(inv.get("status"))
    score = inv.get("score") or {}
    m = st.columns(4)
    m[0].metric("Transaction", inv.get("transaction_id", "-"), border=True)
    m[1].metric("Fraud probability", ui.fmt_prob(score.get("probability")) if score else "-", border=True)
    m[2].metric("Risk band", (score.get("risk_band") or "-").upper() if score else "-", border=True)
    rec = inv.get("recommendation") or {}
    m[3].metric("Recommended action", ui.action_label(rec.get("action")) if rec else "-", border=True)
    st.page_link(
        DETAIL_PAGE,
        label=f"Open transaction {inv.get('transaction_id')}",
        query_params={"txn": inv.get("transaction_id", "")},
        icon=":material/receipt_long:",
    )


def render_findings(inv: dict) -> None:
    rec = inv.get("recommendation")
    if rec:
        with st.container(border=True):
            st.markdown(f"**Recommendation: {ui.action_label(rec.get('action'))}**")
            ui.render_untrusted_markdown(rec.get("rationale"))
            patterns = rec.get("suspected_patterns") or []
            if patterns:
                st.caption("Suspected patterns: " + ", ".join(ui.fmt_label(p) for p in patterns))
            cited = rec.get("cited_chunk_ids") or []
            if cited:
                st.caption("Cites: " + ", ".join(f"`{c}`" for c in cited))

    narrative = inv.get("narrative")
    if narrative:
        source = inv.get("narrative_source")
        st.markdown("##### Investigator narrative")
        st.caption(
            "Drafted by the local LLM - verify before relying on it."
            if source == "llm"
            else "Generated from a deterministic template (LLM not used)."
        )
        with st.container(border=True):
            ui.render_untrusted_markdown(narrative)

    score = inv.get("score") or {}
    contributions = score.get("top_contributions") or []
    evidence = inv.get("evidence") or []
    c1, c2 = st.columns(2, gap="large")
    with c1:
        st.markdown("##### Model drivers (SHAP)")
        chart = ui.shap_chart(contributions)
        if chart is not None:
            st.altair_chart(chart, width="stretch")
        else:
            st.caption("No SHAP explanation available.")
        hist = inv.get("history_summary")
        if hist:
            with st.expander("Customer history summary"):
                st.json(hist, expanded=True)
    with c2:
        st.markdown(f"##### Policy evidence ({len(evidence)})")
        if not evidence:
            st.caption("No policy passages were retrieved.")
        for ev in evidence:
            with st.expander(f"{ev.get('title') or ev.get('source')} - {ev.get('section') or ''}"):
                st.caption(
                    f"`{ev.get('chunk_id')}` · {ev.get('source')} · score {float(ev.get('score') or 0):.3f} "
                    f"({ev.get('retrieval_mode')})"
                )
                ui.render_untrusted_markdown(ev.get("text"))


def render_decision_form(inv: dict) -> None:
    inv_id = inv["investigation_id"]
    rec = inv.get("recommendation") or {}
    st.markdown("#### Analyst decision")
    with st.container(border=True):
        decision = st.radio(
            "Decision",
            list(DECISION_OPTIONS),
            format_func=lambda d: (
                DECISION_OPTIONS[d]
                + (f" ({ui.action_label(rec.get('action'))})" if d == "approve" and rec else "")
            ),
            horizontal=True,
            key=f"decision_{inv_id}",
        )
        final_action = None
        if decision == "override":
            final_action = st.selectbox(
                "Final action",
                list(api.RECOMMENDED_ACTIONS),
                format_func=ui.action_label,
                key=f"final_action_{inv_id}",
            )
        with st.form(f"decision_form_{inv_id}", border=False):
            analyst = st.text_input(
                "Analyst name",
                value=st.session_state.get("analyst_name", ""),
                max_chars=64,
                placeholder="e.g. j.doe",
                help="Recorded in the audit trail.",
            )
            notes = st.text_area(
                "Notes" + (" (required, at least 5 characters)" if decision == "reject" else " (optional)"),
                max_chars=2000,
                placeholder="Reasoning for the decision",
            )
            submitted = st.form_submit_button("Submit decision", type="primary", icon=":material/gavel:")
        if submitted:
            try:
                client.decide(
                    inv_id,
                    decision=decision,
                    analyst=analyst or "",
                    notes=notes or "",
                    final_action=final_action if decision == "override" else None,
                )
            except api.ApiError as err:
                ui.show_error(err, what="Decision not recorded")
            else:
                st.session_state["analyst_name"] = (analyst or "").strip()
                st.toast("Decision recorded. The report has been generated.", icon=":material/check_circle:")
                st.rerun()


def render_outcome(inv: dict) -> None:
    decision = inv.get("decision") or {}
    st.markdown("#### Outcome")
    with st.container(border=True):
        o = st.columns(3)
        o[0].metric("Decision", ui.DECISION_LABELS.get(decision.get("decision"), "-"))
        o[1].metric("Final action", ui.action_label(inv.get("final_action")))
        o[2].metric("Analyst", decision.get("analyst") or "-")
        st.caption(f"Decided {ui.fmt_ts(decision.get('decided_at'))}.")
        if decision.get("notes"):
            st.markdown("**Notes**")
            st.text(decision["notes"])


def render_report(inv: dict) -> None:
    inv_id = inv["investigation_id"]
    st.markdown("#### Investigation report")
    try:
        report = client.get_report(inv_id)
    except api.ApiError as err:
        ui.show_error(err, what="Report unavailable")
        return
    st.download_button(
        "Download report (.md)",
        data=report.encode("utf-8"),
        file_name=f"{inv_id}.md",
        mime="text/markdown",
        icon=":material/download:",
        on_click="ignore",
    )
    rendered, raw = st.tabs(["Rendered", "Markdown source"])
    with rendered, st.container(border=True, height=600):
        ui.render_untrusted_markdown(report)
    with raw:
        st.code(report, language="markdown", wrap_lines=True)


def render_audit(inv_id: str) -> None:
    with st.expander("Audit trail"):
        try:
            entries = client.audit(inv_id)
        except api.ApiError as err:
            ui.show_error(err, what="Audit trail unavailable")
            return
        if not entries:
            st.caption("No audit entries yet.")
            return
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Time": ui.fmt_ts(e.get("created_at")),
                        "Event": ui.fmt_label(e.get("event")),
                        "Actor": e.get("actor"),
                        "Details": ", ".join(f"{k}={v}" for k, v in (e.get("details") or {}).items()),
                    }
                    for e in entries
                ]
            ),
            hide_index=True,
            width="stretch",
        )


def render_investigation(inv: dict) -> None:
    inv_id = inv["investigation_id"]
    render_header(inv)
    status = inv.get("status")
    if status == "failed":
        st.error(f"The investigation failed: {inv.get('error') or 'unknown error'}", icon=":material/error:")
    render_findings(inv)
    if status == "awaiting_approval":
        render_decision_form(inv)
    elif status == "completed":
        render_outcome(inv)
        render_report(inv)
    render_audit(inv_id)


@st.fragment(run_every=3)
def running_view(inv_id: str) -> None:
    """Auto-refreshes while the background investigation runs, then reruns the full page."""
    inv = _load(inv_id)
    if inv is None:
        return
    if inv.get("status") != "running":
        st.rerun(scope="app")
    render_header(inv)
    st.info(
        "The investigation is running (gathering history, retrieving policies, drafting the narrative). "
        "This page refreshes automatically.",
        icon=":material/hourglass_top:",
    )


st.divider()
current = _load(chosen)
if current is not None:
    if current.get("status") == "running":
        running_view(chosen)
    else:
        render_investigation(current)
