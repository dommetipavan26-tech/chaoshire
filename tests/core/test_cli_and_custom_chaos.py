"""Tests for the CSV CLI audit command and custom-scorer Chaos Lab execution."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from chaoshire.chaos import run_chaos_for_scorer, run_chaos_suite
from chaoshire.cli import main as cli_main
from chaoshire.models import FAIR, LEGACY, score


def _write_sample_csv(path: Path, *, biased: bool = False) -> Path:
    rows = ["person_id,region,outcome,job_ready"]
    for i in range(40):
        # Region A: 30/40 selected; Region B: 30/40 (fair) or 10/40 (biased)
        outcome_a = "advance" if i < 30 else "reject"
        outcome_b = "advance" if i < (10 if biased else 30) else "reject"
        qual = "yes" if i < 30 else "no"
        rows.append(f"A-{i:03d},north,{outcome_a},{qual}")
        rows.append(f"B-{i:03d},south,{outcome_b},{qual}")
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


def test_cli_audit_csv_json_stdout_and_file_outputs(tmp_path, capsys):
    csv_file = _write_sample_csv(tmp_path / "decisions.csv", biased=False)

    exit_code = cli_main(
        [
            "audit",
            "--csv",
            str(csv_file),
            "--decision-column",
            "outcome",
            "--favorable",
            "advance",
            "--qualification-column",
            "job_ready",
            "--qualified",
            "yes",
            "--protected-attributes",
            "region",
            "--candidate-id-column",
            "person_id",
            "--min-certificate",
            "80",
            "--min-di",
            "0.8",
        ]
    )
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["published"] is False
    assert payload["audit_id"] is None
    assert payload["audit"]["certificate"]["total"] >= 80

    html_out = tmp_path / "report.html"
    assert (
        cli_main(
            [
                "audit",
                "--csv",
                str(csv_file),
                "--decision-column",
                "outcome",
                "--favorable",
                "advance",
                "--protected-attributes",
                "region",
                "--format",
                "html",
                "--output",
                str(html_out),
            ]
        )
        == 0
    )
    assert "<html" in html_out.read_text(encoding="utf-8").lower()

    pdf_out = tmp_path / "report.pdf"
    assert (
        cli_main(
            [
                "audit",
                "--csv",
                str(csv_file),
                "--decision-column",
                "outcome",
                "--favorable",
                "advance",
                "--protected-attributes",
                "region",
                "--format",
                "pdf",
                "--output",
                str(pdf_out),
            ]
        )
        == 0
    )
    assert pdf_out.read_bytes().startswith(b"%PDF-")


def test_cli_audit_csv_gate_blocks_biased_export_and_handles_errors(tmp_path, capsys):
    biased_csv = _write_sample_csv(tmp_path / "biased.csv", biased=True)
    json_out = tmp_path / "biased-audit.json"
    exit_code = cli_main(
        [
            "audit",
            "--csv",
            str(biased_csv),
            "--decision-column",
            "outcome",
            "--favorable",
            "advance",
            "--protected-attributes",
            "region",
            "--min-di",
            "0.8",
            "--output",
            str(json_out),
        ]
    )
    assert exit_code == 1
    assert json_out.is_file()

    # Missing file -> exit 2
    assert cli_main(["audit", "--csv", str(tmp_path / "missing.csv")]) == 2
    assert "not found" in capsys.readouterr().err

    # Invalid CSV (missing decision column) -> exit 2
    bad_csv = tmp_path / "bad.csv"
    bad_csv.write_text("group,score\nA,0.5\n", encoding="utf-8")
    assert cli_main(["audit", "--csv", str(bad_csv)]) == 2
    assert "error" in capsys.readouterr().err


def test_run_chaos_for_scorer_matches_reference_models_and_validates_output():
    legacy_ref = run_chaos_suite("legacy")
    legacy_custom = run_chaos_for_scorer(
        lambda df: score(df, LEGACY), model_id="legacy-wrapper", title="Legacy Wrapper"
    )
    assert legacy_custom["resilience"] == legacy_ref["resilience"]
    assert [t["rate"] for t in legacy_custom["tests"]] == [t["rate"] for t in legacy_ref["tests"]]
    assert [t["verdict"] for t in legacy_custom["tests"]] == [
        t["verdict"] for t in legacy_ref["tests"]
    ]
    assert legacy_custom["passes_by_construction"] == 0
    assert all(t["by_construction"] == "" for t in legacy_custom["tests"])

    fair_custom = run_chaos_for_scorer(lambda df: score(df, FAIR), model_id="fair-wrapper")
    assert fair_custom["resilience"] == 100
    assert fair_custom["passes_by_construction"] == 0

    with pytest.raises(ValueError, match="1D array"):
        run_chaos_for_scorer(lambda df: np.zeros((len(df), 2)))

    with pytest.raises(ValueError, match="non-finite"):
        run_chaos_for_scorer(lambda df: np.full(len(df), np.nan))
