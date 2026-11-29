"""Model metrics: evaluation of the current (or a chosen) model version and version history."""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
for _p in (_ROOT, _ROOT / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import altair as alt  # noqa: E402
import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from ui import api_client as api  # noqa: E402
from ui import components as ui  # noqa: E402

ui.setup_page("Model metrics", ":material/monitoring:")
client = api.get_client()
ui.sidebar_status(client)

st.title("Model metrics")
st.caption(
    "Hold-out evaluation of the fraud model. Each retrain creates a new version; older versions are kept."
)

try:
    versions_resp = client.model_versions()
except api.ApiError as err:
    ui.show_error(err, what="Could not load model versions")
    st.stop()

versions = versions_resp.get("versions") or []
current = versions_resp.get("current")
if not versions:
    st.info(
        "No trained model yet. Train one with `python -m fraudintel.cli train` (or `make train`).",
        icon=":material/model_training:",
    )
    st.stop()

names = [v["model_version"] for v in versions]
default_idx = names.index(current) if current in names else len(names) - 1
chosen = st.selectbox(
    "Model version",
    names,
    index=default_idx,
    format_func=lambda v: f"{v} (current)" if v == current else v,
)

try:
    metrics = client.model_metrics(chosen)
except api.ApiError as err:
    ui.show_error(err, what=f"Could not load metrics for {chosen}")
    st.stop()

st.caption(
    f"Backend **{metrics.get('backend')}** · trained {ui.fmt_ts(metrics.get('trained_at'))} · "
    f"{int(metrics.get('n_train', 0)):,} train / {int(metrics.get('n_test', 0)):,} test rows · "
    f"fraud rate {float(metrics.get('fraud_rate_test', 0)) * 100:.2f}% (test) · "
    f"data seed {metrics.get('data_seed', '-')}"
)

k = st.columns(6)
k[0].metric(
    "ROC-AUC", f"{float(metrics.get('roc_auc', 0)):.3f}", border=True, help="Ranking quality (1.0 = perfect)"
)
k[1].metric(
    "PR-AUC",
    f"{float(metrics.get('pr_auc', 0)):.3f}",
    border=True,
    help="Precision-recall area; robust to class imbalance",
)
k[2].metric(
    "Precision",
    f"{float(metrics.get('precision', 0)):.3f}",
    border=True,
    help="Share of flagged transactions that are fraud",
)
k[3].metric(
    "Recall", f"{float(metrics.get('recall', 0)):.3f}", border=True, help="Share of fraud that is flagged"
)
k[4].metric("F1", f"{float(metrics.get('f1', 0)):.3f}", border=True)
k[5].metric(
    "Threshold",
    f"{float(metrics.get('threshold', 0)):.2f}",
    border=True,
    help="Probability at or above which a transaction is flagged",
)

left, right = st.columns([2, 3], gap="large")
with left:
    st.markdown("#### Confusion matrix (test set)")
    cm = metrics.get("confusion_matrix") or [[0, 0], [0, 0]]
    try:
        (tn, fp), (fn, tp) = cm
    except (TypeError, ValueError):
        tn = fp = fn = tp = 0
    cm_frame = pd.DataFrame(
        [
            {"Actual": "Legitimate", "Predicted": "Legitimate", "Count": tn},
            {"Actual": "Legitimate", "Predicted": "Fraud", "Count": fp},
            {"Actual": "Fraud", "Predicted": "Legitimate", "Count": fn},
            {"Actual": "Fraud", "Predicted": "Fraud", "Count": tp},
        ]
    )
    base = alt.Chart(cm_frame).encode(
        x=alt.X("Predicted:N", sort=["Legitimate", "Fraud"]),
        y=alt.Y("Actual:N", sort=["Legitimate", "Fraud"]),
    )
    heat = base.mark_rect().encode(
        color=alt.Color("Count:Q", scale=alt.Scale(scheme="blues", type="symlog"), legend=None),
        tooltip=["Actual", "Predicted", alt.Tooltip("Count:Q", format=",")],
    )
    labels = base.mark_text(fontSize=16, fontWeight="bold").encode(
        text=alt.Text("Count:Q", format=","),
        color=alt.condition(
            alt.datum.Count > max(tn, fp, fn, tp) / 4, alt.value("white"), alt.value("black")
        ),
    )
    st.altair_chart((heat + labels).properties(height=260), width="stretch")
    st.caption(f"TN {tn:,} · FP {fp:,} · FN {fn:,} · TP {tp:,}")

with right:
    st.markdown("#### Global feature importance (mean |SHAP|)")
    importance = metrics.get("feature_importance") or {}
    if importance:
        imp = pd.DataFrame(
            {"feature": list(importance), "importance": [float(v) for v in importance.values()]}
        )
        imp = imp.sort_values("importance", ascending=False).head(15)
        st.altair_chart(
            ui.horizontal_bar(imp, "importance", "feature", "mean |SHAP| (log-odds)"), width="stretch"
        )
    else:
        st.caption("No feature importance recorded for this version.")

st.markdown("#### Version history")
history = pd.DataFrame(
    [
        {
            "Version": v.get("model_version"),
            "Current": v.get("model_version") == current,
            "Backend": v.get("backend"),
            "Trained (UTC)": ui.fmt_ts(v.get("trained_at")),
            "ROC-AUC": v.get("roc_auc"),
            "PR-AUC": v.get("pr_auc"),
            "Precision": v.get("precision"),
            "Recall": v.get("recall"),
            "F1": v.get("f1"),
            "Train rows": v.get("n_train"),
        }
        for v in versions
    ]
)
st.dataframe(
    history,
    hide_index=True,
    width="stretch",
    column_config={
        c: st.column_config.NumberColumn(format="%.3f")
        for c in ("ROC-AUC", "PR-AUC", "Precision", "Recall", "F1")
    },
)
