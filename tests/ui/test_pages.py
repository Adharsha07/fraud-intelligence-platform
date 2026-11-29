"""Render every Streamlit page with AppTest while the API client is backed by an in-memory fake (AC11)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from tests.ui import fake_api as fk
from ui import api_client as api

APP = str(Path(__file__).resolve().parents[2] / "ui" / "app.py")
DETAIL = "pages/1_Transaction_Detail.py"
INVESTIGATIONS = "pages/2_Investigations.py"
METRICS = "pages/3_Model_Metrics.py"
POLICIES = "pages/4_Policy_Search.py"
TIMEOUT = 30


@pytest.fixture
def use_fake(monkeypatch: pytest.MonkeyPatch) -> Callable[..., fk.FakeApi]:
    def _install(**kwargs: object) -> fk.FakeApi:
        fake = fk.FakeApi(**kwargs)  # type: ignore[arg-type]
        monkeypatch.setattr(api, "get_client", lambda: fake.client())
        return fake

    return _install


def _run(page: str | None = None, query: dict[str, str] | None = None) -> AppTest:
    at = AppTest.from_file(APP, default_timeout=TIMEOUT)
    if page:
        at.switch_page(page)
    for k, v in (query or {}).items():
        at.query_params[k] = v
    return at.run()


def _text(at: AppTest) -> str:
    parts = [m.value for m in at.markdown] + [c.value for c in at.caption]
    parts += [e.value for e in at.error] + [w.value for w in at.warning] + [i.value for i in at.info]
    parts += [s.value for s in at.subheader] + [t.value for t in at.title]
    return "\n".join(str(p) for p in parts)


def _no_key_leak(at: AppTest) -> None:
    dump = _text(at) + json.dumps([str(m.value) for m in at.metric])
    assert fk.TEST_KEY not in dump


# ----------------------------------------------------------------------------- home / queue


def test_queue_renders(use_fake: Callable[..., fk.FakeApi]) -> None:
    use_fake()
    at = _run()
    assert not at.exception
    assert at.title[0].value == "Flagged transaction queue"
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Flagged transactions"] == "1"
    assert metrics["Awaiting approval"] == "1"
    assert len(at.dataframe) == 1
    assert at.dataframe[0].value["Transaction"].tolist() == [fk.TXN_ID]
    assert "API connected" in [s.value for s in at.sidebar.success]
    _no_key_leak(at)


def test_queue_empty_state(use_fake: Callable[..., fk.FakeApi]) -> None:
    use_fake(empty=True)
    at = _run()
    assert not at.exception
    assert any("queue is empty" in i.value for i in at.info)


def test_queue_api_down_is_friendly(use_fake: Callable[..., fk.FakeApi]) -> None:
    use_fake(down=True)
    at = _run()
    assert not at.exception
    assert any("Cannot reach" in e.value for e in at.error)
    assert any("API unreachable" in e.value for e in at.sidebar.error)


def test_queue_bad_key_is_friendly(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = fk.FakeApi()
    monkeypatch.setattr(api, "get_client", lambda: fake.client("wrong"))
    at = _run()
    assert not at.exception
    assert any("rejected the UI's API key" in e.value for e in at.error)


# ----------------------------------------------------------------------------- transaction detail


def test_detail_renders_with_shap_chart(use_fake: Callable[..., fk.FakeApi]) -> None:
    use_fake()
    at = _run(DETAIL, {"txn": fk.TXN_ID})
    assert not at.exception
    assert fk.TXN_ID in at.subheader[0].value
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Fraud probability"] == "93.0%"
    assert metrics["Model version"] == "v2"
    assert len(at.get("vega_lite_chart")) >= 1  # SHAP bar chart
    # an investigation is already active for this transaction, so "Start" is not offered
    assert not any(b.label == "Start investigation" for b in at.button)
    assert any("already active" in c.value for c in at.caption)
    _no_key_leak(at)


def test_detail_without_id_prompts(use_fake: Callable[..., fk.FakeApi]) -> None:
    use_fake()
    at = _run(DETAIL)
    assert not at.exception
    assert any("Enter a transaction ID" in i.value for i in at.info)


def test_detail_not_found(use_fake: Callable[..., fk.FakeApi]) -> None:
    use_fake()
    at = _run(DETAIL, {"txn": "TXN-99999999"})
    assert not at.exception
    assert any("not found" in e.value for e in at.error)


def test_detail_start_investigation(use_fake: Callable[..., fk.FakeApi]) -> None:
    fake = use_fake(empty=True, advance_running=True)
    fake.empty = False  # transaction exists, but no investigations yet
    at = _run(DETAIL, {"txn": fk.TXN_ID})
    assert not at.exception
    start = next(b for b in at.button if b.label == "Start investigation")
    at = start.click().run()
    assert not at.exception
    assert fake.investigations[fk.INV_RUNNING]["status"] == "awaiting_approval"  # polled until ready
    posts = [r for r in fake.requests if r.method == "POST" and r.url.path.endswith("/investigations")]
    assert json.loads(posts[-1].content) == {"transaction_id": fk.TXN_ID}


# ----------------------------------------------------------------------------- investigations


def test_investigation_awaiting_shows_decision_form(use_fake: Callable[..., fk.FakeApi]) -> None:
    use_fake()
    at = _run(INVESTIGATIONS, {"inv": fk.INV_AWAITING})
    assert not at.exception
    assert at.subheader[0].value == fk.INV_AWAITING
    assert len(at.radio) == 1 and at.radio[0].options
    assert any(t.label == "Analyst name" for t in at.text_input)
    text = _text(at)
    assert "<script>" not in text  # untrusted narrative HTML neutralised
    assert "evil.example/p.png" not in text  # untrusted image removed
    _no_key_leak(at)


def test_investigation_approve_flow(use_fake: Callable[..., fk.FakeApi]) -> None:
    fake = use_fake()
    at = _run(INVESTIGATIONS, {"inv": fk.INV_AWAITING})
    next(t for t in at.text_input if t.label == "Analyst name").input("j.doe")
    at = next(b for b in at.button if b.label == "Submit decision").click().run()
    assert not at.exception
    assert fake.investigations[fk.INV_AWAITING]["status"] == "completed"
    decision = [r for r in fake.requests if r.url.path.endswith("/decision")][-1]
    assert json.loads(decision.content)["decision"] == "approve"


def test_investigation_reject_requires_notes(use_fake: Callable[..., fk.FakeApi]) -> None:
    fake = use_fake()
    at = _run(INVESTIGATIONS, {"inv": fk.INV_AWAITING})
    at.radio[0].set_value("reject")
    at = at.run()
    next(t for t in at.text_input if t.label == "Analyst name").input("j.doe")
    at = next(b for b in at.button if b.label == "Submit decision").click().run()
    assert not at.exception
    assert any("at least 5 characters" in e.value for e in at.error)
    assert not [r for r in fake.requests if r.url.path.endswith("/decision")]


def test_investigation_override_flow(use_fake: Callable[..., fk.FakeApi]) -> None:
    fake = use_fake()
    at = _run(INVESTIGATIONS, {"inv": fk.INV_AWAITING})
    at.radio[0].set_value("override")
    at = at.run()
    next(s for s in at.selectbox if s.label == "Final action").set_value("monitor")
    next(t for t in at.text_input if t.label == "Analyst name").input("j.doe")
    at = next(b for b in at.button if b.label == "Submit decision").click().run()
    assert not at.exception
    assert fake.investigations[fk.INV_AWAITING]["final_action"] == "monitor"


def test_investigation_completed_shows_report(use_fake: Callable[..., fk.FakeApi]) -> None:
    use_fake()
    at = _run(INVESTIGATIONS, {"inv": fk.INV_COMPLETED})
    assert not at.exception
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Decision"] == "Approved"
    assert metrics["Final action"] == "Block card and contact customer"
    assert len(at.get("download_button")) == 1
    assert any("Investigation report" in m.value for m in at.markdown)
    assert any("Investigation report" in c.value for c in at.code)


def test_investigation_running_view(use_fake: Callable[..., fk.FakeApi]) -> None:
    fake = use_fake(empty=True)
    fake.investigations[fk.INV_RUNNING] = fk._inv(fk.INV_RUNNING, "running")
    at = _run(INVESTIGATIONS, {"inv": fk.INV_RUNNING})
    assert not at.exception
    assert any("is running" in i.value for i in at.info)


def test_investigations_empty(use_fake: Callable[..., fk.FakeApi]) -> None:
    use_fake(empty=True)
    at = _run(INVESTIGATIONS)
    assert not at.exception
    assert any("No investigations" in i.value for i in at.info)


# ----------------------------------------------------------------------------- model metrics


def test_model_metrics_renders(use_fake: Callable[..., fk.FakeApi]) -> None:
    use_fake()
    at = _run(METRICS)
    assert not at.exception
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["ROC-AUC"] == "0.950"
    assert metrics["Recall"] == "0.780"
    assert at.selectbox[0].value == "v2"
    assert len(at.get("vega_lite_chart")) == 2  # confusion matrix + importance
    assert len(at.dataframe) == 1


def test_model_metrics_no_model(use_fake: Callable[..., fk.FakeApi]) -> None:
    use_fake(empty=True)
    at = _run(METRICS)
    assert not at.exception
    assert any("No trained model yet" in i.value for i in at.info)


def test_model_metrics_503(use_fake: Callable[..., fk.FakeApi]) -> None:
    use_fake(fail={"/model": (503, {"detail": "registry unavailable", "code": "component_unavailable"})})
    at = _run(METRICS)
    assert not at.exception
    assert any("backend component is unavailable" in w.value for w in at.warning)


# ----------------------------------------------------------------------------- policy search


def test_policy_search_flow(use_fake: Callable[..., fk.FakeApi]) -> None:
    use_fake()
    at = _run(POLICIES)
    assert not at.exception
    at.text_input[0].input("account takeover")
    at = at.button[0].click().run()
    assert not at.exception
    text = _text(at)
    assert "Account Takeover Policy" in text
    assert "evil.example/p.png" not in text
    assert r"\$5" in text  # dollar signs escaped (no LaTeX)


def test_policy_search_too_short(use_fake: Callable[..., fk.FakeApi]) -> None:
    fake = use_fake()
    at = _run(POLICIES)
    at.text_input[0].input("ab")
    at = at.button[0].click().run()
    assert not at.exception
    assert any("at least 3" in w.value for w in at.warning)
    assert not [r for r in fake.requests if r.url.path.endswith("/search")]


def test_policy_page_api_down(use_fake: Callable[..., fk.FakeApi]) -> None:
    use_fake(down=True)
    at = _run(POLICIES)
    assert not at.exception
