"""Policy search: query the indexed fraud / compliance policy documents (RAG retriever)."""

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

EXAMPLES = (
    "account takeover new device",
    "card testing small amounts",
    "when to file a suspicious activity report",
    "impossible travel geo velocity",
)

ui.setup_page("Policy search", ":material/menu_book:")
client = api.get_client()
ui.sidebar_status(client)

st.title("Policy search")
st.caption(
    "Search the internal fraud and compliance policies the investigation agent cites. "
    "Policy text is shown as reference material only."
)

with st.form("policy_search", border=True):
    q1, q2 = st.columns([5, 1], vertical_alignment="bottom")
    query = q1.text_input(
        "Search policies",
        value=st.session_state.get("policy_query", ""),
        max_chars=api.POLICY_QUERY_MAX,
        placeholder="e.g. " + EXAMPLES[0],
    )
    k = q2.number_input("Results", min_value=1, max_value=10, value=4, step=1)
    submitted = st.form_submit_button("Search", type="primary", icon=":material/search:")
st.caption("Try: " + " · ".join(f"*{e}*" for e in EXAMPLES))

query = (query or "").strip()
if submitted:
    st.session_state["policy_query"] = query

if query:
    if len(query) < api.POLICY_QUERY_MIN:
        st.warning(f"Enter at least {api.POLICY_QUERY_MIN} characters.")
    else:
        try:
            result = client.search_policies(query, k=int(k))
        except api.ApiError as err:
            ui.show_error(err, what="Search failed")
        else:
            hits = result.get("results") or []
            mode = result.get("retrieval_mode")
            if not hits:
                st.info(
                    "No matching policy passages. If the index is empty, build it with "
                    "`python -m fraudintel.cli index-policies`.",
                    icon=":material/search_off:",
                )
            else:
                st.caption(
                    f"{len(hits)} passages · retrieval mode: **{mode}** "
                    + ("(embedding similarity)" if mode == "vector" else "(BM25 keyword fallback)")
                )
            for rank, hit in enumerate(hits, start=1):
                with st.container(border=True):
                    t1, t2 = st.columns([5, 1], vertical_alignment="center")
                    t1.markdown(f"**{rank}. {ui.safe_markdown_text(hit.get('title') or hit.get('source'))}**")
                    t2.badge(f"score {float(hit.get('score') or 0):.3f}", color="blue")
                    st.caption(
                        f"Section: {ui.safe_markdown_text(hit.get('section') or '-')} · "
                        f"Source: `{hit.get('source')}` · Chunk: `{hit.get('chunk_id')}`"
                    )
                    ui.render_untrusted_markdown(hit.get("text"))

with st.expander("Indexed policy documents"):
    try:
        docs = client.list_policies()
    except api.ApiError as err:
        ui.show_error(err, what="Could not list policies")
    else:
        if not docs:
            st.caption("The policy index is empty.")
        else:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Document": d.get("title") or d.get("source"),
                            "File": d.get("source"),
                            "Chunks": d.get("n_chunks"),
                        }
                        for d in docs
                    ]
                ),
                hide_index=True,
                width="stretch",
            )
