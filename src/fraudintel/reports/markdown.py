"""Markdown investigation report (ARCHITECTURE.md 4.5, AC8).

The report contains the decision (or "pending"), the recommendation and rationale, the SHAP drivers,
evidence citations with source document names, the narrative and its source (LLM / template).

Security: every free-text value (narrative, policy excerpts, analyst notes) is HTML-stripped and
Markdown-escaped where it lands in a table. Markdown links, images, reference definitions and URL
schemes are neutralised (``![`` / ``](`` escaped, ``https://`` -> ``https[:]//``, ``www.`` -> ``www[.]``) and zero-width /
bidi control characters are removed, so a downloaded report contains no live external links or
images (Security L-06). File names come only from the server-generated
investigation id (validated against ``INV-[0-9a-f]{12}``) - no path traversal.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from fraudintel.agent.prompts import neutralize_markdown, normalize_unicode
from fraudintel.domain.investigation import Investigation, is_valid_investigation_id
from fraudintel.domain.transaction import Transaction

__all__ = ["render_report", "report_path_for", "write_report"]

_TAG_RE = re.compile(r"<[^>]{0,500}>")
_EXCERPT_CHARS = 400


def _plain(text: object) -> str:
    """HTML-stripped plain text; stray angle brackets escaped; links/images/URLs made inert."""
    value = normalize_unicode(str(text if text is not None else ""))
    value = _TAG_RE.sub("", value).replace("<", "&lt;").replace(">", "&gt;")
    return neutralize_markdown(value).strip()


def _cell(text: object) -> str:
    """Safe Markdown table cell (single line, pipes escaped)."""
    return re.sub(r"\s+", " ", _plain(text)).replace("|", "\\|")


def _quote(text: object) -> str:
    """Render free text as a Markdown blockquote (one ``>`` per line)."""
    lines = _plain(text).splitlines() or [""]
    return "\n".join(f"> {line}" if line.strip() else ">" for line in lines)


def _human(value: object) -> str:
    return str(getattr(value, "value", value)).replace("_", " ")


def _fmt_dt(value: object) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S UTC") if hasattr(value, "strftime") else str(value or "-")


def render_report(inv: Investigation, txn: Transaction) -> str:
    """Render a Markdown report for ``inv`` (works for any status; decision shown as pending)."""
    out: list[str] = [f"# Fraud Investigation Report: {inv.investigation_id}", ""]
    out += [
        "> Synthetic demo data. AI-assisted narrative; the action was chosen by a deterministic rule engine "
        "and requires human approval.",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| Investigation | {inv.investigation_id} |",
        f"| Transaction | {_cell(inv.transaction_id)} |",
        f"| Status | {_cell(_human(inv.status))} |",
        f"| Created | {_fmt_dt(inv.created_at)} |",
        f"| Updated | {_fmt_dt(inv.updated_at)} |",
        "",
    ]

    # --- decision
    out += ["## Decision", ""]
    rec_action = inv.recommendation.action if inv.recommendation else None
    if inv.decision is None:
        out += ["**Pending analyst decision.** No action has been finalised.", ""]
    else:
        d = inv.decision
        out += [
            "| Field | Value |",
            "|---|---|",
            f"| Decision | **{_cell(d.decision.value.upper())}** |",
            f"| Analyst | {_cell(d.analyst)} |",
            f"| Decided at | {_fmt_dt(d.decided_at)} |",
            f"| Recommended action | {_cell(rec_action.value if rec_action else '-')} |",
            f"| Final action | **{_cell(inv.final_action.value if inv.final_action else '-')}** |",
            "",
        ]
        if d.notes.strip():
            out += ["Analyst notes:", "", _quote(d.notes), ""]

    # --- transaction
    out += [
        "## Transaction",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| Transaction ID | {_cell(txn.transaction_id)} |",
        f"| Customer | {_cell(txn.customer_id)} |",
        f"| Merchant | {_cell(txn.merchant_id)} ({_cell(_human(txn.merchant_category))}) |",
        f"| Amount | {txn.amount:,.2f} {_cell(txn.currency)} |",
        f"| Timestamp | {_fmt_dt(txn.timestamp)} |",
        f"| Channel | {_cell(_human(txn.channel))} |",
        f"| Country | {_cell(txn.country)} |",
        f"| Device | {_cell(txn.device_id)} |",
        "",
    ]

    # --- score + SHAP drivers
    out += ["## Model Score and SHAP Drivers", ""]
    if inv.score is None:
        out += ["No model score was recorded.", ""]
    else:
        s = inv.score
        out += [
            f"Fraud probability **{s.probability:.3f}** ({_cell(s.risk_band.value)} risk band), "
            f"model `{_cell(s.model_version)}`, base value {s.base_value:.3f} (log-odds).",
            "",
            "| # | Feature | Value | SHAP contribution | Direction | Explanation |",
            "|---|---|---|---|---|---|",
        ]
        for i, c in enumerate(s.top_contributions, start=1):
            direction = "raises risk" if c.contribution > 0 else "lowers risk"
            out.append(
                f"| {i} | `{_cell(c.feature)}` | {c.value:.4g} | {c.contribution:+.4f} | {direction} | "
                f"{_cell(c.description)} |"
            )
        out.append("")

    # --- history
    if inv.history_summary:
        h = inv.history_summary
        out += ["## Customer History", ""]
        for key in ("n_prior", "last_30d_count", "avg_amount", "median_amount", "std_amount", "last_txn_at"):
            if key in h and h[key] is not None:
                val = h[key]
                val = f"{val:,.2f}" if isinstance(val, float) else val
                out.append(f"- {_human(key)}: {_cell(val)}")
        for key in ("countries", "devices"):
            if h.get(key):
                out.append(f"- {key}: {_cell(', '.join(map(str, h[key])))}")
        out.append("")

    # --- recommendation
    out += ["## Recommendation", ""]
    if inv.recommendation is None:
        out += ["No recommendation was produced.", ""]
    else:
        r = inv.recommendation
        patterns = ", ".join(_human(p) for p in r.suspected_patterns) or "none"
        out += [
            f"- Recommended action: **{_cell(r.action.value)}**",
            f"- Suspected patterns: {_cell(patterns)}",
            f"- Cited policy chunks: {_cell(', '.join(r.cited_chunk_ids) or 'none')}",
            "",
            "Rationale:",
            "",
            _quote(r.rationale),
            "",
        ]

    # --- narrative
    source = {"llm": "local LLM", "template": "deterministic template (LLM unavailable)"}.get(
        inv.narrative_source or "", "n/a"
    )
    out += ["## Risk Narrative", "", f"Narrative source: {source}.", ""]
    out += [_quote(inv.narrative) if inv.narrative else "No narrative was produced.", ""]

    # --- evidence
    out += ["## Policy Evidence (citations)", ""]
    if not inv.evidence:
        out += ["No policy evidence indexed or retrieved for this investigation.", ""]
    else:
        out += ["| # | Chunk ID | Source document | Section | Score | Mode |", "|---|---|---|---|---|---|"]
        for i, ev in enumerate(inv.evidence, start=1):
            out.append(
                f"| {i} | `{_cell(ev.chunk_id)}` | {_cell(ev.source)} | {_cell(ev.section)} | "
                f"{ev.score:.3f} | {ev.retrieval_mode} |"
            )
        out.append("")
        for i, ev in enumerate(inv.evidence, start=1):
            excerpt = ev.text if len(ev.text) <= _EXCERPT_CHARS else ev.text[:_EXCERPT_CHARS].rstrip() + "..."
            out += [
                f"**[{i}] {_cell(ev.title)} - {_cell(ev.section)}** (`{_cell(ev.source)}`)",
                "",
                _quote(excerpt),
                "",
            ]

    if inv.error:
        out += ["## Error", "", _quote(inv.error), ""]

    out += [
        "---",
        "",
        "Audit trail: see `GET /api/v1/audit?investigation_id=" + inv.investigation_id + "`.",
        "",
    ]
    return "\n".join(out)


def report_path_for(investigation_id: str, out_dir: Path) -> Path:
    if not is_valid_investigation_id(investigation_id):
        raise ValueError("invalid investigation id")
    return Path(out_dir) / f"{investigation_id}.md"


def write_report(inv: Investigation, txn: Transaction, out_dir: Path) -> Path:
    """Write ``{out_dir}/{investigation_id}.md`` atomically and return its path."""
    path = report_path_for(inv.investigation_id, out_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    content = render_report(inv, txn)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".report-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path
