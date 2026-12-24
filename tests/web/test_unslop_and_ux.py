"""Regression tests for the Night Ledger unslop cleanup and v0.26.0 UI wiring."""

from __future__ import annotations

from pathlib import Path

WEB_DIR = Path(__file__).resolve().parents[2] / "chaoshire" / "web"
CSS = (WEB_DIR / "static" / "chaoshire.css").read_text(encoding="utf-8")
JS = (WEB_DIR / "static" / "chaoshire.js").read_text(encoding="utf-8")


def test_css_removes_glassmorphism_and_sheen_ai_template_tells() -> None:
    assert "backdrop-filter:blur" not in CSS
    assert "-webkit-backdrop-filter:blur" not in CSS
    assert "linear-gradient(125deg" not in CSS
    assert "linear-gradient(145deg" not in CSS
    assert "radial-gradient(ellipse at 85% 0%" not in CSS
    assert "box-shadow:0 12px 30px" not in CSS
    assert CSS.count(":root{") == 1


def test_css_defines_v26_panel_and_contrast_classes() -> None:
    for selector in (
        ".contrast-card",
        ".kg-path-item",
        ".kg-chain",
        ".inv-controls",
        ".inv-claim",
        ".inv-meta",
        ".drift-banner",
    ):
        assert selector in CSS, selector


def test_js_fixes_chart_legend_tailwind_leak_and_stale_tabs() -> None:
    assert "rgba(251,113,133" not in JS
    assert "card contrast-card" in JS
    assert "Bars are brass at or above 80% of the highest group rate, clay below it." in JS
    assert "Bars are cream at or above 80%" not in JS
    assert "if(currentSection==='filtered')loadFiltered();" in JS
    assert "if(currentSection==='agent')loadAgent();" in JS


def test_js_wires_v26_endpoints_without_agent_overclaim() -> None:
    assert "/api/graph/proxy-paths?model=" in JS
    assert "/api/agent/investigate" in JS
    assert "/api/audits/drift" in JS
    assert 'id="kg-proxy-panel"' in JS
    assert 'id="run-investigate"' in JS
    assert "Fairness Review Agent" not in JS
    assert "Review Agent" not in JS
    assert "not an AI agent" in JS
    assert "no AI agent or language model is involved" in JS


def test_layout_alignment_and_finding_formatting() -> None:
    assert (
        "header,nav,.audit-strip,footer{background:transparent;max-width:1120px;margin:0 auto}"
        in CSS
    )
    assert ".agent-head>div{flex:1 1 260px;min-width:0}" in CSS
    assert ".grid{display:grid;gap:14px;align-items:stretch}" in CSS
    assert "const fmtVal=" in JS
    assert "JSON.stringify(f.threshold)" not in JS
    assert '<div class="bar badbar">' in JS
