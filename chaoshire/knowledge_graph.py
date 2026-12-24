"""Embedded Fairness Knowledge Graph (FKG) and multi-hop proxy discovery.

Models hiring-fairness lineage as a typed, queryable property graph using only
standard Python, NumPy, and Pandas — zero external graph database required:

* **Nodes:** ``ModelVersion``, ``Feature``, ``ProtectedAttribute``,
  ``ChaosExperiment``, ``MitigationControl``, and ``Regulation``.
* **Edges:** ``USES_FEATURE``, ``PROXIES_FOR``, ``CORRELATES_WITH``,
  ``EXPOSES_RISK_ON``, ``MITIGATES``, ``PROHIBITED_UNDER``, and ``GOVERNED_BY``.
* **Privacy boundary:** Only aggregate association statistics (correlation
  ratio eta, Cramer's V, Pearson ``|r|``) and domain-ontology links enter the
  graph. Raw candidate rows, names, and identifiers are never stored as nodes.
"""

from __future__ import annotations

from collections import deque
from math import sqrt
from typing import Any

import numpy as np
import pandas as pd

from .chaos import run_chaos_suite
from .data import DEMO_DATA
from .metrics import audit, worst_disparate_impact
from .models import (
    FEATURE_LABELS,
    MODEL_META,
    build_decisions,
    feature_components,
    get_model,
)
from .services import THRESHOLD_CONTRAST_STATUTE

SCHEMA_VERSION = "chaoshire.kg.v1"
PRIMARY_ATTRIBUTES: tuple[str, ...] = ("gender", "ethnicity", "age_band")
CONTINUOUS_FEATURES: tuple[str, ...] = ("skills", "experience", "education", "certs", "prestige")
BINARY_FEATURES: tuple[str, ...] = ("gap",)
DIRECT_PROTECTED_MAP: dict[str, str] = {
    "gender_M": "gender",
    "gender_NB": "gender",
    "eth_G2": "ethnicity",
    "eth_G3": "ethnicity",
    "age_36-50": "age_band",
    "age_50+": "age_band",
}
EMPIRICAL_MIN_STRENGTH = 0.08

#: Domain-ontology proxy links capturing structural relationships that remain
#: relevant even when a specific sample is small or shifted.
DOMAIN_PROXY_ONTOLOGY: tuple[tuple[str, str, float, str], ...] = (
    (
        "prestige",
        "ethnicity",
        0.35,
        "College prestige correlates with socioeconomic/community access.",
    ),
    ("gap", "gender", 0.30, "Career gaps disproportionately affect caregivers."),
    ("gap", "age_band", 0.25, "Career gaps interact with mid/late-career returners."),
)

#: Maps Chaos Lab experiment IDs to the protected attribute(s) they stress.
CHAOS_TARGET_ATTRIBUTES: dict[str, tuple[str, ...]] = {
    "gender_swap": ("gender",),
    "ethnicity_swap": ("ethnicity",),
    "intersectional_swap": ("gender", "ethnicity"),
    "adversarial": ("ethnicity",),
    "gap_stress": ("gender", "age_band"),
    "age_stress": ("age_band",),
}

REGULATIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "reg:title_vii_2000e_2_l",
        "type": "Regulation",
        "label": THRESHOLD_CONTRAST_STATUTE,
        "properties": {
            "jurisdiction": "United States",
            "name": "Civil Rights Act of 1991, § 106",
            "summary": "Prohibits different cutoff scores or score adjustments by protected group.",
        },
    },
    {
        "id": "reg:eeoc_four_fifths",
        "type": "Regulation",
        "label": "EEOC Four-Fifths Rule",
        "properties": {
            "jurisdiction": "United States",
            "threshold": 0.8,
            "summary": "Adverse-impact screening heuristic: lowest selection rate >= 80% of highest.",
        },
    },
    {
        "id": "reg:nyc_ll144",
        "type": "Regulation",
        "label": "NYC Local Law 144",
        "properties": {
            "jurisdiction": "New York City, US",
            "summary": "Requires annual independent bias audits of automated employment decision tools.",
        },
    },
    {
        "id": "reg:eu_ai_act_annex_iii",
        "type": "Regulation",
        "label": "EU AI Act Annex III (Employment)",
        "properties": {
            "jurisdiction": "European Union",
            "summary": "Classifies recruitment/selection AI as high-risk requiring audit logs and oversight.",
        },
    },
)

MITIGATIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "mitigation:blind",
        "type": "MitigationControl",
        "label": "Blind screening",
        "properties": {
            "available": True,
            "description": "Zeroes all direct protected-attribute weights.",
        },
        "targets": ("gender_M", "gender_NB", "eth_G2", "eth_G3", "age_36-50", "age_50+"),
        "regulations": (
            ("reg:eeoc_four_fifths", "GOVERNED_BY"),
            ("reg:nyc_ll144", "GOVERNED_BY"),
            ("reg:eu_ai_act_annex_iii", "GOVERNED_BY"),
        ),
    },
    {
        "id": "mitigation:proxy",
        "type": "MitigationControl",
        "label": "Proxy removal",
        "properties": {
            "available": True,
            "description": "Drops college prestige and reduces career-gap penalty weight.",
        },
        "targets": ("prestige", "gap"),
        "regulations": (
            ("reg:eeoc_four_fifths", "GOVERNED_BY"),
            ("reg:eu_ai_act_annex_iii", "GOVERNED_BY"),
        ),
    },
    {
        "id": "mitigation:threshold_contrast",
        "type": "MitigationControl",
        "label": "Per-group threshold calibration (research contrast only)",
        "properties": {
            "available": False,
            "research_only": True,
            "description": "Excluded from remediations; unlawful in US employment testing.",
        },
        "targets": ("gender_M", "gender_NB", "eth_G2", "eth_G3", "age_36-50", "age_50+"),
        "regulations": (("reg:title_vii_2000e_2_l", "PROHIBITED_UNDER"),),
    },
)


def _correlation_ratio(categories: pd.Series, values: pd.Series) -> float:
    """Empirical correlation ratio eta in [0, 1] for categorical vs numeric series."""
    frame = pd.DataFrame(
        {"cat": categories.astype(str), "val": pd.to_numeric(values, errors="coerce")}
    )
    frame = frame.dropna()
    if len(frame) < 2:
        return 0.0
    grand_mean = float(frame["val"].mean())
    total_ss = float(((frame["val"] - grand_mean) ** 2).sum())
    if total_ss <= 0.0:
        return 0.0
    between_ss = 0.0
    for _, group in frame.groupby("cat"):
        between_ss += len(group) * (float(group["val"].mean()) - grand_mean) ** 2
    return float(min(1.0, max(0.0, sqrt(between_ss / total_ss))))


def _cramers_v(series_a: pd.Series, series_b: pd.Series) -> float:
    """Bias-free Cramer's V association in [0, 1] between two categorical series."""
    table = pd.crosstab(series_a.astype(str), series_b.astype(str)).to_numpy(dtype=float)
    n = float(table.sum())
    if n <= 0.0 or min(table.shape) < 2:
        return 0.0
    row_sums = table.sum(axis=1, keepdims=True)
    col_sums = table.sum(axis=0, keepdims=True)
    expected = (row_sums @ col_sums) / n
    valid = expected > 0
    chi2 = float((((table - expected) ** 2) / np.where(valid, expected, 1.0))[valid].sum())
    denom = n * (min(table.shape) - 1)
    return float(min(1.0, max(0.0, sqrt(chi2 / denom)))) if denom > 0 else 0.0


def _pearson_abs(series_a: pd.Series, series_b: pd.Series) -> float:
    a = pd.to_numeric(series_a, errors="coerce").to_numpy(dtype=float)
    b = pd.to_numeric(series_b, errors="coerce").to_numpy(dtype=float)
    mask = np.isfinite(a) & np.isfinite(b)
    if mask.sum() < 2:
        return 0.0
    if np.std(a[mask]) == 0.0 or np.std(b[mask]) == 0.0:
        return 0.0
    corr = float(np.corrcoef(a[mask], b[mask])[0, 1])
    return float(min(1.0, max(0.0, abs(corr)))) if np.isfinite(corr) else 0.0


def empirical_feature_associations(
    data: pd.DataFrame | None = None,
    *,
    min_strength: float = EMPIRICAL_MIN_STRENGTH,
) -> list[dict[str, Any]]:
    """Compute aggregate feature-to-attribute and feature-to-feature associations."""
    frame = DEMO_DATA if data is None else data
    components = feature_components(frame)
    associations: list[dict[str, Any]] = []

    for feature in CONTINUOUS_FEATURES:
        if feature not in components:
            continue
        for attr in PRIMARY_ATTRIBUTES:
            if attr not in frame.columns:
                continue
            strength = _correlation_ratio(frame[attr], components[feature])
            if strength >= min_strength:
                associations.append(
                    {
                        "source": f"feat:{feature}",
                        "target": f"attr:{attr}",
                        "type": "PROXIES_FOR",
                        "strength": round(strength, 4),
                        "method": "empirical_eta",
                    }
                )

    for feature in BINARY_FEATURES:
        if feature not in components:
            continue
        for attr in PRIMARY_ATTRIBUTES:
            if attr not in frame.columns:
                continue
            strength = _cramers_v(components[feature], frame[attr])
            if strength >= min_strength:
                associations.append(
                    {
                        "source": f"feat:{feature}",
                        "target": f"attr:{attr}",
                        "type": "PROXIES_FOR",
                        "strength": round(strength, 4),
                        "method": "empirical_cramers_v",
                    }
                )

    numeric_keys = [k for k in (*CONTINUOUS_FEATURES, *BINARY_FEATURES) if k in components]
    for index, feat_a in enumerate(numeric_keys):
        for feat_b in numeric_keys[index + 1 :]:
            strength = _pearson_abs(components[feat_a], components[feat_b])
            if strength >= min_strength:
                associations.append(
                    {
                        "source": f"feat:{feat_a}",
                        "target": f"feat:{feat_b}",
                        "type": "CORRELATES_WITH",
                        "strength": round(strength, 4),
                        "method": "empirical_pearson_abs",
                    }
                )
    return associations


def build_fairness_graph(
    model: str = "legacy",
    *,
    include_chaos: bool = True,
    data: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """Construct the deterministic Fairness Knowledge Graph for a reference model."""
    if model not in MODEL_META:
        raise ValueError(
            f"Unknown reference model '{model}'. Available models: {', '.join(MODEL_META)}."
        )
    frame = DEMO_DATA if data is None else data
    coefficients = get_model(model)
    audited = audit(build_decisions(coefficients, data=frame))
    worst = worst_disparate_impact(audited)

    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []

    def add_node(node_id: str, node_type: str, label: str, properties: dict[str, Any]) -> None:
        nodes[node_id] = {
            "id": node_id,
            "type": node_type,
            "label": label,
            "properties": properties,
        }

    def add_edge(
        source: str,
        target: str,
        edge_type: str,
        properties: dict[str, Any] | None = None,
    ) -> None:
        edges.append(
            {
                "id": f"{source}-[{edge_type}]->{target}",
                "source": source,
                "target": target,
                "type": edge_type,
                "properties": dict(properties or {}),
            }
        )

    model_node_id = f"model:{model}"
    add_node(
        model_node_id,
        "ModelVersion",
        MODEL_META[model]["title"],
        {
            "model_id": model,
            "certificate_score": audited["certificate"]["total"],
            "certificate_grade": audited["certificate"]["grade"],
            "worst_disparate_impact": worst["disparate_impact"] if worst else None,
            "worst_attribute": worst["attribute"] if worst else None,
        },
    )

    attr_lookup = {entry["attribute"]: entry for entry in audited["attributes"]}
    for attr in PRIMARY_ATTRIBUTES:
        info = attr_lookup.get(attr, {})
        add_node(
            f"attr:{attr}",
            "ProtectedAttribute",
            attr,
            {
                "disparate_impact": info.get("disparate_impact"),
                "di_pass": info.get("di_pass"),
                "parity_gap": info.get("parity_gap"),
                "eq_opp_gap": info.get("eq_opp_gap"),
            },
        )

    known_features = set(CONTINUOUS_FEATURES) | set(BINARY_FEATURES) | set(DIRECT_PROTECTED_MAP)
    active_features = {
        key for key, weight in coefficients.items() if key != "intercept" and float(weight) != 0.0
    }
    for feature in sorted(known_features | active_features):
        weight = float(coefficients.get(feature, 0.0))
        is_direct = feature in DIRECT_PROTECTED_MAP
        is_proxy = feature in ("prestige", "gap")
        add_node(
            f"feat:{feature}",
            "Feature",
            FEATURE_LABELS.get(feature, feature),
            {
                "feature_key": feature,
                "direct_protected": is_direct,
                "known_proxy": is_proxy,
                "active_in_model": weight != 0.0,
            },
        )
        if weight != 0.0:
            add_edge(
                model_node_id,
                f"feat:{feature}",
                "USES_FEATURE",
                {"weight": round(weight, 6), "abs_weight": round(abs(weight), 6)},
            )
        if is_direct:
            add_edge(
                f"feat:{feature}",
                f"attr:{DIRECT_PROTECTED_MAP[feature]}",
                "PROXIES_FOR",
                {"strength": 1.0, "method": "direct_protected", "direct_protected": True},
            )

    seen_proxy_pairs: set[tuple[str, str, str]] = set()
    for assoc in empirical_feature_associations(frame):
        add_edge(
            assoc["source"],
            assoc["target"],
            assoc["type"],
            {"strength": assoc["strength"], "method": assoc["method"]},
        )
        seen_proxy_pairs.add((assoc["source"], assoc["target"], assoc["type"]))

    for feature, attr, strength, rationale in DOMAIN_PROXY_ONTOLOGY:
        pair = (f"feat:{feature}", f"attr:{attr}", "PROXIES_FOR")
        if pair not in seen_proxy_pairs:
            add_edge(
                pair[0],
                pair[1],
                "PROXIES_FOR",
                {
                    "strength": strength,
                    "method": "domain_ontology",
                    "rationale": rationale,
                },
            )

    if include_chaos:
        chaos = run_chaos_suite(model, evidence_limit=0)
        for test in chaos["tests"]:
            chaos_id = f"chaos:{test['id']}"
            add_node(
                chaos_id,
                "ChaosExperiment",
                test["name"],
                {
                    "test_id": test["id"],
                    "verdict": test["verdict"],
                    "rate": test["rate"],
                    "by_construction": bool(test.get("by_construction")),
                    "fixture_limited": bool(test.get("fixture_limit")),
                },
            )
            for attr in CHAOS_TARGET_ATTRIBUTES.get(test["id"], ()):
                add_edge(
                    chaos_id,
                    f"attr:{attr}",
                    "EXPOSES_RISK_ON",
                    {"flip_rate": test["rate"], "verdict": test["verdict"]},
                )

    for reg in REGULATIONS:
        add_node(reg["id"], reg["type"], reg["label"], dict(reg["properties"]))

    for mit in MITIGATIONS:
        add_node(mit["id"], mit["type"], mit["label"], dict(mit["properties"]))
        for feature in mit["targets"]:
            if f"feat:{feature}" in nodes:
                add_edge(mit["id"], f"feat:{feature}", "MITIGATES", {})
        for reg_id, edge_type in mit["regulations"]:
            add_edge(mit["id"], reg_id, edge_type, {})

    sorted_nodes = [nodes[key] for key in sorted(nodes)]
    sorted_edges = sorted(edges, key=lambda item: (item["type"], item["source"], item["target"]))
    node_types: dict[str, int] = {}
    for node in sorted_nodes:
        node_types[node["type"]] = node_types.get(node["type"], 0) + 1
    edge_types: dict[str, int] = {}
    for edge in sorted_edges:
        edge_types[edge["type"]] = edge_types.get(edge["type"], 0) + 1

    return {
        "schema": SCHEMA_VERSION,
        "model": model,
        "summary": {
            "node_count": len(sorted_nodes),
            "edge_count": len(sorted_edges),
            "node_types": dict(sorted(node_types.items())),
            "edge_types": dict(sorted(edge_types.items())),
        },
        "nodes": sorted_nodes,
        "edges": sorted_edges,
    }


def discover_proxy_paths(
    model: str = "legacy",
    *,
    max_hops: int = 3,
    min_risk: float = 0.01,
    data: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """Find weighted, cycle-free paths from active model features to protected attributes."""
    hop_limit = max(1, min(int(max_hops), 4))
    risk_floor = max(0.0, float(min_risk))
    graph = build_fairness_graph(model, include_chaos=False, data=data)
    node_map = {node["id"]: node for node in graph["nodes"]}

    feature_weights: dict[str, float] = {}
    adjacency: dict[str, list[tuple[str, float, dict[str, Any]]]] = {}
    for edge in graph["edges"]:
        if edge["type"] == "USES_FEATURE":
            feature_weights[edge["target"]] = float(edge["properties"].get("weight", 0.0))
        elif edge["type"] == "PROXIES_FOR":
            strength = float(edge["properties"].get("strength", 0.0))
            adjacency.setdefault(edge["source"], []).append((edge["target"], strength, edge))
        elif edge["type"] == "CORRELATES_WITH":
            strength = float(edge["properties"].get("strength", 0.0))
            adjacency.setdefault(edge["source"], []).append((edge["target"], strength, edge))
            adjacency.setdefault(edge["target"], []).append((edge["source"], strength, edge))

    paths: list[dict[str, Any]] = []

    def dfs(
        start_feature: str,
        start_weight: float,
        current: str,
        visited: set[str],
        path_nodes: list[str],
        path_edges: list[dict[str, Any]],
        product: float,
    ) -> None:
        if len(path_edges) >= hop_limit:
            return
        for neighbor, strength, edge in adjacency.get(current, ()):
            if neighbor in visited or neighbor.startswith("model:"):
                continue
            next_product = product * strength
            risk = abs(start_weight) * next_product
            if risk < risk_floor:
                continue
            next_node = node_map.get(neighbor)
            if next_node is None:
                continue
            next_nodes = [*path_nodes, neighbor]
            next_edges = [
                *path_edges,
                {
                    "source": current,
                    "target": neighbor,
                    "type": edge["type"],
                    "strength": round(strength, 4),
                    "method": edge["properties"].get("method", "unknown"),
                },
            ]
            if next_node["type"] == "ProtectedAttribute":
                is_direct = bool(edge["properties"].get("direct_protected"))
                hops = len(next_edges)
                chain = " -> ".join(node_map[n]["label"] for n in next_nodes)
                paths.append(
                    {
                        "feature": start_feature.removeprefix("feat:"),
                        "target_attribute": neighbor.removeprefix("attr:"),
                        "hops": hops,
                        "feature_weight": round(start_weight, 6),
                        "path_risk": round(risk, 6),
                        "direct_protected": is_direct,
                        "nodes": next_nodes,
                        "edges": next_edges,
                        "explanation": (
                            f"Direct protected attribute weight ({start_weight:+.4f}): {chain}."
                            if is_direct
                            else f"{hops}-hop proxy path (risk {risk:.4f}): {chain}."
                        ),
                    }
                )
            elif next_node["type"] == "Feature":
                dfs(
                    start_feature,
                    start_weight,
                    neighbor,
                    visited | {neighbor},
                    next_nodes,
                    next_edges,
                    next_product,
                )

    for feature_id, weight in sorted(feature_weights.items()):
        if weight == 0.0:
            continue
        dfs(feature_id, weight, feature_id, {feature_id}, [feature_id], [], 1.0)

    paths.sort(key=lambda item: (-item["path_risk"], item["hops"], item["feature"]))
    return {
        "schema": SCHEMA_VERSION,
        "model": model,
        "max_hops": hop_limit,
        "min_risk": risk_floor,
        "path_count": len(paths),
        "direct_protected_paths": sum(1 for p in paths if p["direct_protected"]),
        "indirect_proxy_paths": sum(1 for p in paths if not p["direct_protected"]),
        "paths": paths,
    }


def extract_subgraph(
    model: str = "legacy",
    *,
    center_id: str,
    hops: int = 2,
    data: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """Extract a bounded k-hop GraphRAG neighborhood around any node ID."""
    hop_limit = max(1, min(int(hops), 3))
    graph = build_fairness_graph(model, include_chaos=True, data=data)
    node_map = {node["id"]: node for node in graph["nodes"]}
    if center_id not in node_map:
        raise KeyError(f"Unknown knowledge-graph node '{center_id}'.")

    adjacency: dict[str, set[str]] = {node_id: set() for node_id in node_map}
    for edge in graph["edges"]:
        adjacency[edge["source"]].add(edge["target"])
        adjacency[edge["target"]].add(edge["source"])

    visited: set[str] = {center_id}
    queue: deque[tuple[str, int]] = deque([(center_id, 0)])
    while queue:
        current, depth = queue.popleft()
        if depth >= hop_limit:
            continue
        for neighbor in sorted(adjacency.get(current, ())):
            if neighbor not in visited:
                visited.add(neighbor)
                queue.append((neighbor, depth + 1))

    sub_nodes = [node for node in graph["nodes"] if node["id"] in visited]
    sub_edges = [
        edge for edge in graph["edges"] if edge["source"] in visited and edge["target"] in visited
    ]
    center = node_map[center_id]
    return {
        "schema": SCHEMA_VERSION,
        "model": model,
        "center_id": center_id,
        "center_label": center["label"],
        "hops": hop_limit,
        "node_count": len(sub_nodes),
        "edge_count": len(sub_edges),
        "nodes": sub_nodes,
        "edges": sub_edges,
        "context_summary": (
            f"Subgraph around '{center['label']}' ({center['type']}) within {hop_limit} hop(s) "
            f"for model '{model}': {len(sub_nodes)} node(s) and {len(sub_edges)} edge(s)."
        ),
    }
