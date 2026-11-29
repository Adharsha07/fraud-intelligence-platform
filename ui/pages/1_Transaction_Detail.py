"""Transaction detail: score, SHAP explanation, customer history and "Start investigation"."""

from __future__ import annotations

import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
for _p in (_ROOT, _ROOT / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from ui import api_client as api  # noqa: E402
from ui import components as ui  # noqa: E402

INVESTIGATIONS_PAGE = "pages/2_Investigations.py"
START_POLL_SECONDS = 8.0
POLL_INTERVAL_S = 1.0

ui.setup_page("Transaction detail", ":material/receipt_long:")
client = api.get_client()
ui.sidebar_status(client)

st.title("Transaction detail")

# ----------------------------------------------------------------------------- which transaction
default_id = st.query_params.get("txn") or st.session_state.get("selected_txn") or ""
with st.form("txn_lookup", border=False):
    l1, l2 = st.columns([4, 1], vertical_alignment="bottom")
    entered = l1.text_input("Transaction ID", value=default_id, placeholder="TXN-00000001", max_chars=12)
    l2.form_submit_button("Load", icon=":material/search:", width="stretch")

txn_id = (entered or "").strip().upper()
if not txn_id:
    st.info("Enter a transaction ID, or pick one from the flagged queue.", icon=":material/info:")
    st.page_link("app.py", label="Back to the flagged queue", icon=":material/inbox:")
    st.stop()
if not api.TRANSACTION_ID_RE.fullmatch(txn_id):
    st.error("Transaction IDs look like TXN-00000001.")
    st.stop()
st.session_state["selected_txn"] = txn_id
if st.query_params.get("txn") != txn_id:
    st.query_params["txn"] = txn_id

try:
    detail = client.get_transaction(txn_id)
except api.ApiError as err:
    ui.show_error(err, what=f"Could not load {txn_id}")
    st.stop()

txn = detail["transaction"]
score = detail.get("score")
history = detail.get("history") or {}
inv_refs = detail.get("investigations") or []

# ----------------------------------------------------------------------------- header
h1, h2 = st.columns([3, 1], vertical_alignment="center")
with h1:
    st.subheader(f"{txn_id}  ·  {ui.fmt_amount(txn.get('amount'), txn.get('currency'))}")
    st.caption(
        f"{ui.fmt_label(txn.get('merchant_category'))} at {txn.get('merchant_id')} · "
        f"{ui.fmt_label(txn.get('channel'))} · {txn.get('country')} · {ui.fmt_ts(txn.get('timestamp'))}"
    )
with h2:
    ui.risk_badge(score.get("risk_band") if score else None)

m = st.columns(4)
m[0].metric(
    "Fraud probability", ui.fmt_prob(score.get("probability")) if score else "Not scored", border=True
)
m[1].metric("Risk band", (score.get("risk_band") or "-").upper() if score else "-", border=True)
m[2].metric("Flagged for review", ("Yes" if score.get("flagged") else "No") if score else "-", border=True)
m[3].metric("Model version", score.get("model_version", "-") if score else "-", border=True)

left, right = st.columns([3, 2], gap="large")

# ----------------------------------------------------------------------------- explanation
with left:
    st.markdown("#### Why the model scored it this way")
    if not score:
        st.info("This transaction has not been scored yet.", icon=":material/pending:")
        if st.button("Score now", icon=":material/calculate:"):
            try:
                with st.spinner("Scoring..."):
                    client.score_transaction(txn_id)
                st.rerun()
            except api.ApiError as err:
                ui.show_error(err, what="Scoring failed")
    else:
        contributions = score.get("top_contributions") or []
        chart = ui.shap_chart(contributions)
        if chart is None:
            st.info("No SHAP explanation is stored for this score.")
        else:
            st.altair_chart(chart, width="stretch")
            st.caption(
                "Bars show each feature's SHAP contribution in log-odds: positive values push the score "
                f"towards fraud, negative values away from it. Base value {float(score.get('base_value', 0)):+.3f}."
            )
            shap = ui.shap_frame(contributions)
            st.dataframe(
                shap[["feature", "value", "contribution", "description"]].rename(
                    columns={
                        "feature": "Feature",
                        "value": "Value",
                        "contribution": "Contribution",
                        "description": "Explanation",
                    }
                ),
                hide_index=True,
                width="stretch",
                column_config={
                    "Value": st.column_config.NumberColumn(format="%.3f"),
                    "Contribution": st.column_config.NumberColumn(format="%+.3f"),
                },
            )
        st.caption(f"Scored {ui.fmt_ts(score.get('scored_at'))}.")

    with st.expander("Transaction fields"):
        fields = {
            "Transaction ID": txn.get("transaction_id"),
            "Customer": txn.get("customer_id"),
            "Merchant": txn.get("merchant_id"),
            "Merchant category": ui.fmt_label(txn.get("merchant_category")),
            "Amount": ui.fmt_amount(txn.get("amount"), txn.get("currency")),
            "Timestamp": ui.fmt_ts(txn.get("timestamp")),
            "Channel": ui.fmt_label(txn.get("channel")),
            "Device": txn.get("device_id"),
            "Country": txn.get("country"),
            "Location": f"{txn.get('latitude')}, {txn.get('longitude')}",
        }
        st.table(
            pd.DataFrame({"Field": list(fields), "Value": [str(v) for v in fields.values()]}).set_index(
                "Field"
            )
        )

# ----------------------------------------------------------------------------- history + investigation
with right:
    st.markdown("#### Customer history (before this transaction)")
    with st.container(border=True):
        hc = st.columns(2)
        hc[0].metric("Prior transactions", f"{int(history.get('n_prior') or 0):,}")
        hc[1].metric("Last 30 days", f"{int(history.get('last_30d_count') or 0):,}")
        avg = history.get("avg_amount")
        hc2 = st.columns(2)
        hc2[0].metric("Average amount", ui.fmt_amount(avg) if avg is not None else "-")
        hc2[1].metric("Last transaction", ui.fmt_ts(history.get("last_txn_at")).replace(" UTC", ""))
        countries = history.get("countries") or []
        devices = history.get("devices") or []
        new_country = bool(countries) and txn.get("country") not in countries
        new_device = bool(devices) and txn.get("device_id") not in devices
        st.caption(
            f"Countries seen: {', '.join(countries) or 'none'}"
            + ("  \n**New country for this customer.**" if new_country else "")
        )
        st.caption(
            f"Devices seen: {len(devices)}" + ("  \n**New device for this customer.**" if new_device else "")
        )

    st.markdown("#### Investigation")
    with st.container(border=True):
        active = [r for r in inv_refs if r.get("status") in ("running", "awaiting_approval")]
        if inv_refs:
            for ref in inv_refs:
                r1, r2 = st.columns([3, 2], vertical_alignment="center")
                with r1:
                    st.page_link(
                        INVESTIGATIONS_PAGE,
                        label=f"{ref['investigation_id']} · updated {ui.fmt_ts(ref.get('updated_at'))}",
                        query_params={"inv": ref["investigation_id"]},
                        icon=":material/folder_open:",
                    )
                with r2:
                    ui.status_badge(ref.get("status"))
        else:
            st.caption("No investigations yet for this transaction.")

        if active:
            st.caption("An investigation is already active; review it on the Investigations page.")
        else:
            st.caption(
                "Starting an investigation gathers customer history and policy evidence, drafts a "
                "narrative and proposes an action. A human decision is always required."
            )
            if st.button("Start investigation", type="primary", icon=":material/play_arrow:"):
                try:
                    result = client.start_investigation(txn_id)
                except api.ApiError as err:
                    ui.show_error(err, what="Could not start the investigation")
                else:
                    inv = result["investigation"]
                    inv_id = inv["investigation_id"]
                    st.session_state["selected_inv"] = inv_id
                    if not result["created"]:
                        st.info(f"An investigation was already active: {inv_id}.")
                    status = inv.get("status")
                    with st.status("Investigation running...", expanded=False) as box:
                        deadline = time.monotonic() + START_POLL_SECONDS
                        while status == "running" and time.monotonic() < deadline:
                            time.sleep(POLL_INTERVAL_S)
                            try:
                                status = client.get_investigation(inv_id).get("status")
                            except api.ApiError:
                                break
                        if status == "running":
                            box.update(label="Still running in the background", state="running")
                        elif status == "failed":
                            box.update(label="Investigation failed", state="error")
                        else:
                            box.update(
                                label=f"Investigation {ui.STATUS_LABELS.get(status, status)}",
                                state="complete",
                            )
                    st.page_link(
                        INVESTIGATIONS_PAGE,
                        label=f"Open {inv_id}",
                        query_params={"inv": inv_id},
                        icon=":material/arrow_forward:",
                    )

st.page_link("app.py", label="Back to the flagged queue", icon=":material/arrow_back:")
