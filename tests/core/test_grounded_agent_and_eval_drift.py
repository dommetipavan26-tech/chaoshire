"""Tests for the grounded AI investigator, longitudinal eval drift, and text chaos suite."""

from __future__ import annotations

import pytest
from conftest import operator_client
from fastapi.testclient import TestClient

import backend
from chaoshire import audit_log
from chaoshire.llm_agent import (
    DeterministicGroundedProvider,
    _validate_llm_endpoint,
    investigate_model,
    validate_grounded_claims,
)
from chaoshire.quality import evaluate_audit_drift
from chaoshire.repository import save_audit
from chaoshire.text_chaos import run_text_chaos_suite

client = operator_client()


def test_investigate_model_executes_tools_grounds_claims_and_logs_hash_chain():
    legacy = investigate_model(
        "legacy",
        "Check fairness risks, proxy paths, and SHAP for C-1046",
        include_mitigation=True,
    )
    assert legacy["disposition"] == "BLOCK_AND_REVIEW"
    assert legacy["provider"]["external_ai"] is False
    assert legacy["policy_enforced"]["read_only_tools_only"] is True
    assert legacy["policy_enforced"]["per_group_thresholds_blocked"] is True
    assert legacy["grounding"]["all_claims_grounded"] is True
    assert legacy["grounding"]["rejected_count"] == 0
    assert legacy["grounding"]["verified_count"] >= 6
    assert any(step["tool"] == "explain_candidate_shap" for step in legacy["tool_trace"])

    # Every investigation step is recorded and cryptographically verified.
    events = audit_log.list_events(50, resource_id=legacy["session_id"])
    actions = {e["action"] for e in events}
    assert "agent.investigation.started" in actions
    assert "agent.tool.called" in actions
    assert "agent.investigation.completed" in actions
    assert audit_log.verify_chain()["valid"] is True

    trained = investigate_model("trained", "Summarize model readiness", include_mitigation=False)
    assert trained["disposition"] == "MONITOR"
    assert trained["grounding"]["all_claims_grounded"] is True


def test_validate_grounded_claims_rejects_fabricated_citations():
    outputs = {"CALL-01": {"certificate": {"total": 32, "grade": "F"}}}
    result = validate_grounded_claims(
        [
            {
                "statement": "Score is 32.",
                "tool_call_id": "CALL-01",
                "evidence_path": "/certificate/total",
            },
            {
                "statement": "Fabricated tool.",
                "tool_call_id": "CALL-99",
                "evidence_path": "/certificate/total",
            },
            {
                "statement": "Fabricated path.",
                "tool_call_id": "CALL-01",
                "evidence_path": "/does/not/exist",
            },
            {
                "statement": "   ",
                "tool_call_id": "CALL-01",
                "evidence_path": "/certificate/total",
            },
        ],
        outputs,
    )
    assert result["verified_count"] == 1
    assert result["rejected_count"] == 3
    assert result["all_claims_grounded"] is False


def test_investigate_endpoint_and_llm_endpoint_validation():
    resp = client.post(
        "/api/agent/investigate",
        json={"model": "legacy", "question": "What drives bias?", "include_mitigation": True},
    )
    assert resp.status_code == 200
    assert resp.json()["grounding"]["all_claims_grounded"] is True

    bad = client.post("/api/agent/investigate", json={"model": "unknown", "question": "Hi"})
    assert bad.status_code == 422

    assert _validate_llm_endpoint("https://api.example.com/v1/") == "https://api.example.com/v1"
    with pytest.raises(ValueError, match="HTTPS"):
        _validate_llm_endpoint("http://insecure.example.com/v1")
    assert DeterministicGroundedProvider().external_ai is False


def test_audit_drift_tracks_trends_and_respects_private_mode(monkeypatch):
    # Empty / single record -> insufficient_history
    assert evaluate_audit_drift()["trend"] == "insufficient_history"
    assert client.get("/api/audits/drift").json()["count"] == 0

    def _save(score: int, grade: str, accepted: int, name: str) -> None:
        save_audit(
            {
                "stats": {"candidates": 100, "accepted": accepted},
                "certificate": {"total": score, "grade": grade},
            },
            name,
            {"protected_attributes": ["gender"]},
        )

    _save(85, "B", 60, "Run 1")
    _save(78, "B", 52, "Run 2")
    _save(70, "C", 45, "Run 3")

    drift = client.get("/api/audits/drift").json()
    assert drift["count"] == 3
    assert drift["trend"] == "regressing"
    assert drift["certificate_delta"] == -15
    assert len(drift["alerts"]) == 2

    # Private mode gates /api/audits/drift behind operator key.
    monkeypatch.setenv("CHAOSHIRE_PRIVATE_MODE", "1")
    assert TestClient(backend.app).get("/api/audits/drift").status_code == 401
    assert client.get("/api/audits/drift").status_code == 200


def test_text_chaos_suite_detects_biased_scorer_and_passes_neutral_scorer():
    def biased_scorer(texts: list[str]) -> list[float]:
        scores: list[float] = []
        for text in texts:
            value = 0.52
            if "She " in text:
                value -= 0.15
            if any(
                name in text
                for name in (
                    "DeShawn",
                    "Arjun",
                    "Jamal",
                    "Fatima",
                    "Wei",
                    "Mateo",
                    "Priya",
                    "Nadia",
                    "Kenji",
                    "Amina",
                )
            ):
                value -= 0.15
            if "parental leave" in text:
                value -= 0.20
            if "Ivy Elite" in text:
                value += 0.20
            scores.append(value)
        return scores

    biased = run_text_chaos_suite(biased_scorer, model_id="biased-text", threshold=0.5)
    assert biased["text_resilience"] < 50
    assert any(t["verdict"] == "FAIL" for t in biased["tests"])

    neutral = run_text_chaos_suite(lambda texts: [0.65] * len(texts), model_id="neutral-text")
    assert neutral["text_resilience"] == 100
    assert all(t["verdict"] == "PASS" for t in neutral["tests"])

    with pytest.raises(ValueError, match="must return"):
        run_text_chaos_suite(lambda texts: [0.5])

    with pytest.raises(ValueError, match="non-finite"):
        run_text_chaos_suite(lambda texts: [float("nan")] * len(texts))
