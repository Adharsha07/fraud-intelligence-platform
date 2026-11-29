"""Pure helpers in ui.components (safe markdown, formatting, SHAP frame)."""

from __future__ import annotations

from ui import components as ui


def test_safe_markdown_strips_images_and_neutralises_links() -> None:
    text = "See ![pixel](http://evil.example/t.png) and [click](http://evil.example/x) now"
    out = ui.safe_markdown_text(text)
    assert "evil.example/t.png" not in out
    assert "[image removed: pixel]" in out
    assert "click (`http://evil.example/x`)" in out
    assert "](" not in out


def test_safe_markdown_reference_images_and_defs() -> None:
    out = ui.safe_markdown_text("![a][ref]\n\n[ref]: http://evil.example/a.png\n")
    assert "evil.example" not in out


def test_safe_markdown_escapes_html_and_dollars() -> None:
    out = ui.safe_markdown_text("<img src=x onerror=alert(1)> costs $5 and $10")
    assert "<img" not in out
    assert "&lt;img" in out
    assert r"\$5" in out and r"\$10" in out


def test_safe_markdown_keeps_formatting() -> None:
    assert ui.safe_markdown_text("# Title\n\n**bold** and `code`") == "# Title\n\n**bold** and `code`"
    assert ui.safe_markdown_text(None) == ""


def test_formatting() -> None:
    assert ui.fmt_amount("4999.9", "USD") == "4,999.90 USD"
    assert ui.fmt_prob(0.934) == "93.4%"
    assert ui.fmt_prob(None) == "not scored"
    assert ui.fmt_ts("2026-03-01T12:30:00Z") == "2026-03-01 12:30 UTC"
    assert ui.action_label("step_up_auth") == "Step-up authentication"
    assert ui.fmt_label("digital_goods") == "Digital goods"


def test_shap_frame_sorted_by_abs_contribution() -> None:
    frame = ui.shap_frame(
        [
            {"feature": "a", "value": 1, "contribution": 0.1, "description": ""},
            {"feature": "b", "value": 1, "contribution": -0.9, "description": ""},
            {"feature": "c", "value": 1, "contribution": 0.5, "description": ""},
        ]
    )
    assert list(frame["feature"]) == ["b", "c", "a"]
    assert list(frame["direction"]) == ["Decreases risk", "Increases risk", "Increases risk"]
    assert ui.shap_chart([]) is None
    assert ui.shap_chart([{"feature": "a", "value": 1, "contribution": 0.2, "description": "x"}]) is not None
