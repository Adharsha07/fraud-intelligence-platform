"""Home: flagged transaction queue (ARCHITECTURE.md section 2). Run with scripts/run_ui.sh."""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
for _p in (_ROOT, _ROOT / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from ui import api_client as api  # noqa: E402
from ui import components as ui  # noqa: E402

DETAIL_PAGE = "pages/1_Transaction_Detail.py"
INVESTIGATIONS_PAGE = "pages/2_Investigations.py"

QUEUE_FILTERS = {
    "All flagged": {"flagged": True, "risk_band": None},
    "High risk": {"flagged": True, "risk_band": "high"},
    "Medium risk": {"flagged": True, "risk_band": "medium"},
    "All transactions": {"flagged": None, "risk_band": None},
}

ui.setup_page("Flagged queue", ":material/inbox:")
client = api.get_client()
ui.sidebar_status(client)

st.title("Flagged transaction queue")
st.caption(
    "Transactions scored at or above the review threshold, highest fraud probability first. "
    "Select a row to open its details, explanation and investigation."
)

# ----------------------------------------------------------------------------- KPIs
kpi = st.columns(4)
try:
    flagged_total = client.list_transactions(flagged=True, limit=1)["total"]
    high_total = client.list_transactions(flagged=True, risk_band="high", limit=1)["total"]
    awaiting_total = client.list_investigations(status="awaiting_approval", limit=1)["total"]
    completed_total = client.list_investigations(status="completed", limit=1)["total"]
except api.ApiError as err:
    ui.show_error(err, what="Could not load the queue")
    st.stop()

kpi[0].metric("Flagged transactions", f"{flagged_total:,}", border=True)
kpi[1].metric("High risk", f"{high_total:,}", border=True)
kpi[2].metric("Awaiting approval", f"{awaiting_total:,}", border=True)
kpi[3].metric("Completed investigations", f"{completed_total:,}", border=True)

# ----------------------------------------------------------------------------- filters
f1, f2, f3 = st.columns([3, 1, 1], vertical_alignment="bottom")
with f1:
    view = st.segmented_control(
        "Queue view", list(QUEUE_FILTERS), default="All flagged", required=True, key="queue_view"
    )
with f2:
    page_size = st.selectbox("Rows per page", [25, 50, 100, 200], index=1, key="queue_page_size")
filters = QUEUE_FILTERS[view or "All flagged"]

try:
    first = client.list_transactions(**filters, limit=1)
except api.ApiError as err:
    ui.show_error(err, what="Could not load the queue")
    st.stop()
total = int(first["total"])
n_pages = max(1, -(-total // page_size))
with f3:
    page = st.number_input("Page", min_value=1, max_value=n_pages, value=1, step=1, key="queue_page")

try:
    listing = client.list_transactions(**filters, limit=page_size, offset=(int(page) - 1) * page_size)
except api.ApiError as err:
    ui.show_error(err, what="Could not load the queue")
    st.stop()

items = listing["items"]
if not items:
    if view == "All transactions":
        st.info(
            "No transactions yet. Generate and ingest data first: `make demo` "
            "(or `python -m fraudintel.cli generate`, `ingest`, `train`, `score-all`).",
            icon=":material/inbox:",
        )
    else:
        st.info(
            "The queue is empty: no transactions are flagged for this view. If data was just ingested, "
            "score it with `python -m fraudintel.cli score-all`.",
            icon=":material/task_alt:",
        )
    st.stop()

frame = pd.DataFrame(
    [
        {
            "Transaction": it.get("transaction_id"),
            "Time (UTC)": pd.to_datetime(it.get("timestamp"), utc=True, errors="coerce"),
            "Amount": float(it.get("amount") or 0),
            "Currency": it.get("currency"),
            "Merchant category": ui.fmt_label(it.get("merchant_category")),
            "Channel": ui.fmt_label(it.get("channel")),
            "Country": it.get("country"),
            "Fraud probability": it.get("probability"),
            "Risk": (it.get("risk_band") or "unscored").upper(),
            "Customer": it.get("customer_id"),
        }
        for it in items
    ]
)

st.caption(
    f"Showing {listing['offset'] + 1:,}-{listing['offset'] + len(items):,} of {total:,} "
    f"({view.lower() if view else 'all flagged'})."
)
selection = st.dataframe(
    frame,
    hide_index=True,
    width="stretch",
    on_select="rerun",
    selection_mode="single-row",
    key="queue_table",
    column_config={
        "Time (UTC)": st.column_config.DatetimeColumn(format="YYYY-MM-DD HH:mm"),
        "Amount": st.column_config.NumberColumn(format="%.2f"),
        "Fraud probability": st.column_config.ProgressColumn(
            min_value=0.0,
            max_value=1.0,
            format="percent",
            help="Model probability that the transaction is fraud",
        ),
    },
)

rows = selection.selection.rows if selection is not None else []
selected_id = items[rows[0]]["transaction_id"] if rows else None

c1, c2 = st.columns([2, 3], vertical_alignment="bottom")
with c1:
    if selected_id:
        if st.button(f"Open {selected_id}", type="primary", icon=":material/open_in_new:"):
            st.session_state["selected_txn"] = selected_id
            st.switch_page(DETAIL_PAGE, query_params={"txn": selected_id})
    else:
        st.caption("Select a row in the table to open the transaction.")
with c2, st.form("jump_to_txn", border=False):
    j1, j2 = st.columns([3, 1], vertical_alignment="bottom")
    jump = j1.text_input("Go to transaction ID", placeholder="TXN-00000001", max_chars=12)
    if j2.form_submit_button("Open", icon=":material/search:"):
        jump = (jump or "").strip().upper()
        if api.TRANSACTION_ID_RE.fullmatch(jump):
            st.session_state["selected_txn"] = jump
            st.switch_page(DETAIL_PAGE, query_params={"txn": jump})
        else:
            st.error("Transaction IDs look like TXN-00000001.")
