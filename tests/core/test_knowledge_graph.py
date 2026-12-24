"""Tests for the embedded Fairness Knowledge Graph and multi-hop proxy discovery."""

from __future__ import annotations

import json

import pytest
from conftest import operator_client

from chaoshire.knowledge_graph import (
    SCHEMA_VERSION,
    build_fairness_graph,
    discover_proxy_paths,
    empirical_feature_associations,
    extract_subgraph,
)

client = operator_client()


def test_build_fairness_graph_is_deterministic_complete_and_pii_free():
    first = build_fairness_graph("legacy", include_chaos=True)
    second = build_fairness_graph("legacy", include_chaos=True)
    assert first == second
    assert first["schema"] == SCHEMA_VERSION

    node_types = set(first["summary"]["node_types"])
    assert node_types == {
        "ModelVersion",
        "Feature",
        "ProtectedAttribute",
        "ChaosExperiment",
        "MitigationControl",
        "Regulation",
    }

    # Statutory prohibition edge exists for per-group threshold calibration.
    prohibited = [
        edge
        for edge in first["edges"]
        if edge["type"] == "PROHIBITED_UNDER"
        and edge["source"] == "mitigation:threshold_contrast"
        and edge["target"] == "reg:title_vii_2000e_2_l"
    ]
    assert len(prohibited) == 1

    # No candidate IDs or personal names enter the graph.
    serialized = json.dumps(first)
    assert "C-1000" not in serialized
    assert "Zara Garcia" not in serialized


def test_build_fairness_graph_rejects_unknown_model():
    with pytest.raises(ValueError, match="Unknown reference model"):
        build_fairness_graph("nonexistent")


def test_empirical_associations_detect_prestige_ethnicity_proxy():
    associations = empirical_feature_associations()
    prestige_eth = [
        edge
        for edge in associations
        if edge["source"] == "feat:prestige" and edge["target"] == "attr:ethnicity"
    ]
    assert len(prestige_eth) == 1
    assert prestige_eth[0]["method"] == "empirical_eta"
    assert prestige_eth[0]["strength"] >= 0.08


def test_discover_proxy_paths_contrasts_legacy_against_merit_only_models():
    legacy = discover_proxy_paths("legacy", max_hops=3, min_risk=0.001)
    assert legacy["direct_protected_paths"] >= 4
    assert legacy["indirect_proxy_paths"] >= 1
    assert any(
        p["feature"] == "prestige" and p["target_attribute"] == "ethnicity" for p in legacy["paths"]
    )

    trained = discover_proxy_paths("trained", max_hops=3, min_risk=0.001)
    assert trained["direct_protected_paths"] == 0
    assert not any(p["feature"] in {"prestige", "gap"} for p in trained["paths"])

    fair = discover_proxy_paths("fair", max_hops=3, min_risk=0.001)
    assert fair["direct_protected_paths"] == 0


def test_discover_multi_hop_proxy_path_through_correlated_feature():
    from chaoshire.data import DEMO_DATA

    correlated = DEMO_DATA.copy()
    # Introduce a strong synthetic link between skills and college prestige so
    # traversal discovers the 2-hop chain: skills -> prestige -> ethnicity.
    correlated["skills"] = (correlated["prestige"] * 100.0).clip(5, 100).round(0)
    result = discover_proxy_paths("trained", max_hops=3, min_risk=0.01, data=correlated)
    multi_hop = [
        p
        for p in result["paths"]
        if p["hops"] == 2 and p["feature"] == "skills" and p["target_attribute"] == "ethnicity"
    ]
    assert multi_hop
    assert multi_hop[0]["nodes"] == ["feat:skills", "feat:prestige", "attr:ethnicity"]
    assert multi_hop[0]["direct_protected"] is False
    assert "2-hop proxy path" in multi_hop[0]["explanation"]


def test_extract_subgraph_and_graph_api_endpoints():
    sub = extract_subgraph("legacy", center_id="feat:prestige", hops=1)
    assert sub["center_id"] == "feat:prestige"
    assert sub["node_count"] >= 3
    assert "Prestige" in sub["context_summary"] or "prestige" in sub["context_summary"].lower()

    resp = client.get("/api/graph", params={"model": "trained", "include_chaos": "true"})
    assert resp.status_code == 200
    assert resp.json()["model"] == "trained"

    paths_resp = client.get("/api/graph/proxy-paths", params={"model": "legacy", "max_hops": 2})
    assert paths_resp.status_code == 200
    assert paths_resp.json()["direct_protected_paths"] >= 4

    sub_resp = client.get(
        "/api/graph/subgraph/reg:title_vii_2000e_2_l",
        params={"model": "legacy", "hops": 1},
    )
    assert sub_resp.status_code == 200
    assert any(n["id"] == "mitigation:threshold_contrast" for n in sub_resp.json()["nodes"])

    missing_resp = client.get("/api/graph/subgraph/node:does-not-exist", params={"model": "legacy"})
    assert missing_resp.status_code == 404
