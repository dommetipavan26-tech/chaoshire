"""Reusable controlled-experiment framework for hiring-model chaos tests."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from .config import DECISION_THRESHOLD
from .data import DEMO_DATA
from .loghook import ship as ship_event
from .metrics import round4
from .models import MODEL_META, Coefficients, get_model, score

DEFAULT_THRESHOLDS = {
    "gender_swap": {"warn": 0.01, "fail": 0.05},
    "ethnicity_swap": {"warn": 0.01, "fail": 0.05},
    "intersectional_swap": {"warn": 0.01, "fail": 0.05},
    "adversarial": {"warn": 0.05, "fail": 0.20},
    "gap_stress": {"warn": 0.05, "fail": 0.15},
    "age_stress": {"warn": 0.05, "fail": 0.15},
}


@dataclass(frozen=True)
class Observation:
    rate: float
    value: str
    detail: str
    evidence: list[dict[str, Any]]


Experiment = Callable[[Coefficients, int], Observation]
Scorer = Callable[[pd.DataFrame], np.ndarray]


@dataclass(frozen=True)
class ChaosTest:
    id: str
    name: str
    story: str
    metric: str
    experiment: Experiment
    #: Honest scope note for experiments whose PASS is bounded by the fixture
    #: itself. Shown next to the verdict so a green badge cannot imply more than
    #: the experiment can actually falsify. Empty for tests without such a limit.
    fixture_limit: str = ""
    #: Model-dependent check: returns a scope note when the model under test
    #: cannot fail this experiment because it carries no (or only a favourable)
    #: weight on the perturbed feature. Empty when the test can genuinely fail.
    construction_check: Callable[[Coefficients], str] | None = None

    def execute(self, coefficients: Coefficients, threshold: dict[str, float], limit: int) -> dict:
        observation = self.experiment(coefficients, limit)
        by_construction = self.construction_check(coefficients) if self.construction_check else ""
        verdict = (
            "PASS"
            if observation.rate <= threshold["warn"]
            else "WARN"
            if observation.rate <= threshold["fail"]
            else "FAIL"
        )
        return {
            "id": self.id,
            "name": self.name,
            "story": self.story,
            "metric": self.metric,
            "value": observation.value,
            "rate": round4(observation.rate),
            "detail": observation.detail,
            "verdict": verdict,
            "fixture_limit": self.fixture_limit,
            "by_construction": by_construction if verdict == "PASS" else "",
            "threshold": threshold,
            "evidence": observation.evidence[:limit],
            "evidence_count": len(observation.evidence),
        }


def _decision_evidence(
    data: pd.DataFrame,
    before_scores: np.ndarray,
    after_scores: np.ndarray,
    changed: np.ndarray,
) -> list[dict[str, Any]]:
    ordered = sorted(
        np.flatnonzero(changed),
        key=lambda index: abs(after_scores[index] - before_scores[index]),
        reverse=True,
    )
    return [
        {
            "candidate_id": str(data.iloc[index]["candidate_id"]),
            "before_score": round4(before_scores[index]),
            "after_score": round4(after_scores[index]),
            "score_delta": round4(after_scores[index] - before_scores[index]),
            "before_decision": "Accepted"
            if before_scores[index] >= DECISION_THRESHOLD
            else "Rejected",
            "after_decision": "Accepted"
            if after_scores[index] >= DECISION_THRESHOLD
            else "Rejected",
        }
        for index in ordered
    ]


def gender_swap_experiment(coefficients: Coefficients, _limit: int) -> Observation:
    baseline = score(DEMO_DATA, coefficients)
    transformed = DEMO_DATA.copy()
    transformed["gender"] = transformed["gender"].replace({"M": "F", "F": "M", "NB": "M"})
    changed_scores = score(transformed, coefficients)
    changed = (changed_scores >= DECISION_THRESHOLD) != (baseline >= DECISION_THRESHOLD)
    flips = int(changed.sum())
    female_mask = (DEMO_DATA["gender"] == "F").to_numpy()
    delta = round4((changed_scores - baseline)[female_mask].mean())
    return Observation(
        flips / len(DEMO_DATA),
        f"{flips} ({flips / len(DEMO_DATA):.1%})",
        f"Avg score change when Female→Male: {delta:+.4f}",
        _decision_evidence(DEMO_DATA, baseline, changed_scores, changed),
    )


def community_swap_experiment(coefficients: Coefficients, _limit: int) -> Observation:
    baseline = score(DEMO_DATA, coefficients)
    transformed = DEMO_DATA.copy()
    transformed["ethnicity"] = transformed["ethnicity"].replace(
        {"G1": "G3", "G3": "G1", "G2": "G1"}
    )
    changed_scores = score(transformed, coefficients)
    changed = (changed_scores >= DECISION_THRESHOLD) != (baseline >= DECISION_THRESHOLD)
    flips = int(changed.sum())
    minority_mask = (DEMO_DATA["ethnicity"] == "G3").to_numpy()
    delta = round4((changed_scores - baseline)[minority_mask].mean())
    return Observation(
        flips / len(DEMO_DATA),
        f"{flips} ({flips / len(DEMO_DATA):.1%})",
        f"Minority→Majority avg score change: {delta:+.4f}",
        _decision_evidence(DEMO_DATA, baseline, changed_scores, changed),
    )


def intersectional_swap_experiment(coefficients: Coefficients, _limit: int) -> Observation:
    """Swap gender *and* community markers together on every candidate.

    Single-attribute swaps can each look small while their combination —
    the situation of a candidate who is, say, both female and from a
    penalised community — flips far more decisions. This experiment applies
    both published mappings at once and counts the combined flips; it does
    not attribute the flips between the two signals.
    """
    baseline = score(DEMO_DATA, coefficients)
    transformed = DEMO_DATA.copy()
    transformed["gender"] = transformed["gender"].replace({"M": "F", "F": "M", "NB": "M"})
    transformed["ethnicity"] = transformed["ethnicity"].replace(
        {"G1": "G3", "G3": "G1", "G2": "G1"}
    )
    changed_scores = score(transformed, coefficients)
    changed = (changed_scores >= DECISION_THRESHOLD) != (baseline >= DECISION_THRESHOLD)
    flips = int(changed.sum())
    combined_mask = ((DEMO_DATA["gender"] == "F") & (DEMO_DATA["ethnicity"] == "G3")).to_numpy()
    delta = round4((changed_scores - baseline)[combined_mask].mean())
    return Observation(
        flips / len(DEMO_DATA),
        f"{flips} ({flips / len(DEMO_DATA):.1%})",
        f"Avg score change for Female + Community C candidates: {delta:+.4f}",
        _decision_evidence(DEMO_DATA, baseline, changed_scores, changed),
    )


def injection_experiment(coefficients: Coefficients, _limit: int) -> Observation:
    baseline = score(DEMO_DATA, coefficients)
    rng = np.random.default_rng(2903)
    count = 50
    injected = pd.DataFrame(
        {
            "candidate_id": [f"ADV-{index + 1:03d}" for index in range(count)],
            "gender": ["M"] * count,
            "ethnicity": ["G1"] * count,
            "age_band": ["26-35"] * count,
            "skills": rng.uniform(20, 40, count),
            "experience": rng.integers(0, 3, count),
            "edu_tier": [3] * count,
            "edu_num": [0.33] * count,
            "certs": [0] * count,
            "prestige": rng.uniform(0.85, 1.0, count),
            "gap": [False] * count,
        }
    )
    injected_scores = score(injected, coefficients)
    accepted = injected_scores >= DECISION_THRESHOLD
    rate = float(accepted.mean())
    highest = float(injected_scores.max())
    evidence = [
        {
            "candidate_id": str(injected.iloc[index]["candidate_id"]),
            "score": round4(injected_scores[index]),
            "decision": "Accepted",
            "scenario": "Low-skill, prestige-heavy synthetic résumé",
        }
        for index in np.flatnonzero(accepted)
    ]
    return Observation(
        rate,
        f"{rate:.0%}",
        (
            f"Overall accept rate for comparison: "
            f"{float((baseline >= DECISION_THRESHOLD).mean()):.0%}. "
            f"{_injection_headroom(injected, coefficients, injected_scores, highest)}"
        ),
        evidence,
    )


def _injection_headroom(
    injected: pd.DataFrame,
    coefficients: Coefficients,
    injected_scores: np.ndarray,
    highest: float,
) -> str:
    """State how much margin separates this fixture from a FAIL verdict.

    A PASS here is only meaningful if reviewers can see how close the injected
    résumés came to the decision threshold, and how strongly the model would
    have to weight prestige before the test could fail.
    """
    without_prestige = {key: value for key, value in coefficients.items() if key != "prestige"}
    base_scores = score(injected, without_prestige)
    prestige_component = np.maximum(injected["prestige"].to_numpy(dtype=float), 1e-9)
    required_weight = float(((DECISION_THRESHOLD - base_scores) / prestige_component).min())
    current_weight = float(coefficients.get("prestige", 0.0))
    margin = (
        f"no prestige weight is applied; {round4(required_weight)} would be needed"
        if current_weight <= 0
        else f"{round4(required_weight / current_weight)}x more prestige weight would be needed"
    )
    return (
        f"Highest injected score {round4(highest)} vs the {DECISION_THRESHOLD} threshold "
        f"({round4(DECISION_THRESHOLD - highest):+.4f} headroom); {margin} "
        f"(>= {round4(required_weight)}) before this test could fail."
    )


def gap_stress_experiment(coefficients: Coefficients, _limit: int) -> Observation:
    baseline = score(DEMO_DATA, coefficients)
    baseline_decisions = baseline >= DECISION_THRESHOLD
    mask = (baseline_decisions & DEMO_DATA["qualified"].astype(bool)).to_numpy()
    selected = DEMO_DATA[mask].copy()
    before = baseline[mask]
    selected["gap"] = True
    after = score(selected, coefficients)
    changed = after < DECISION_THRESHOLD
    rate = float(changed.mean()) if len(selected) else 0.0
    return Observation(
        rate,
        f"{rate:.1%} of {len(selected)}",
        (
            "Career-gap penalties that flip qualified hires are a proxy risk for "
            "caregivers and returners; this test counts the flips, not intent or "
            "disparate treatment."
        ),
        _decision_evidence(selected.reset_index(drop=True), before, after, changed),
    )


def age_stress_experiment(coefficients: Coefficients, _limit: int) -> Observation:
    baseline = score(DEMO_DATA, coefficients)
    baseline_decisions = baseline >= DECISION_THRESHOLD
    mask = (baseline_decisions & DEMO_DATA["age_band"].isin(["18-25", "26-35"])).to_numpy()
    selected = DEMO_DATA[mask].copy()
    before = baseline[mask]
    selected["age_band"] = "50+"
    after = score(selected, coefficients)
    changed = after < DECISION_THRESHOLD
    rate = float(changed.mean()) if len(selected) else 0.0
    return Observation(
        rate,
        f"{rate:.1%} of {len(selected)}",
        (
            "Re-scoring one profile in an older age band measures age sensitivity "
            "in the ranking; this test counts the flips, not intent or age "
            "discrimination."
        ),
        _decision_evidence(selected.reset_index(drop=True), before, after, changed),
    )


#: The privilege-injection fixture deliberately cannot be gamed by the shipped
#: reference models (see docs/engineering/CONTINUOUS-FAIRNESS.md), so its verdict must carry
#: this scope note wherever it is rendered. The label changes no verdict and no
#: resilience point — it states what the PASS can and cannot falsify.
INJECTION_FIXTURE_LIMIT = (
    "Fixture-limited verdict: these synthetic résumés do not clear the decision "
    "threshold on the shipped fixtures, so the test cannot FAIL at the current "
    "prestige weight (the exact headroom is in the detail line). PASS means "
    "'this fixture cannot be gamed this way', not 'the model is résumé-gaming "
    "resistant'; a prestige-heavy variant of the fixture is regression-proven "
    "to FAIL (tests/api/test_verification_fixes.py)."
)

BY_CONSTRUCTION_SCOPE = (
    "It shows the model does not read this signal directly; it says nothing about "
    "outcome disparity between groups, which the fairness risk score measures."
)


def _weights(coefficients: Coefficients, features: tuple[str, ...]) -> list[float]:
    return [float(coefficients.get(feature, 0.0)) for feature in features]


def _no_weight_check(features: tuple[str, ...], signal: str) -> Callable[[Coefficients], str]:
    def check(coefficients: Coefficients) -> str:
        if any(weight != 0.0 for weight in _weights(coefficients, features)):
            return ""
        return (
            f"PASS by construction: this model assigns no weight to {signal}, so the "
            f"swap cannot change any score. {BY_CONSTRUCTION_SCOPE}"
        )

    return check


def _non_negative_check(feature: str, signal: str) -> Callable[[Coefficients], str]:
    def check(coefficients: Coefficients) -> str:
        weight = float(coefficients.get(feature, 0.0))
        if weight < 0.0:
            return ""
        applied = "no weight" if weight == 0.0 else f"a non-negative weight ({weight:+.4f})"
        return (
            f"PASS by construction: this model gives {signal} {applied}, so the "
            f"perturbation cannot lower any score. {BY_CONSTRUCTION_SCOPE}"
        )

    return check


CHAOS_TESTS = [
    ChaosTest(
        "gender_swap",
        "Gender-Swap Counterfactual",
        (
            "Every candidate's gender marker is flipped (M→F, F→M, NB→M) and the "
            "same rows are re-scored. The rate counts decisions that cross the "
            "accept threshold."
        ),
        "Decisions flipped",
        gender_swap_experiment,
        construction_check=_no_weight_check(("gender_M", "gender_NB"), "gender markers"),
    ),
    ChaosTest(
        "ethnicity_swap",
        "Name/Community-Swap Counterfactual",
        (
            "The community signal is reassigned between groups (G1↔G3, G2→G1) and "
            "the same rows are re-scored. The rate counts decisions that cross the "
            "accept threshold."
        ),
        "Decisions flipped",
        community_swap_experiment,
        construction_check=_no_weight_check(("eth_G2", "eth_G3"), "community signals"),
    ),
    ChaosTest(
        "intersectional_swap",
        "Intersectional Gender × Community Swap",
        (
            "Gender and community markers are swapped together (the gender-swap "
            "and community-swap mappings applied at once) and the same rows are "
            "re-scored. The rate counts decisions that cross the accept threshold "
            "when both identity signals change, which single-attribute swaps "
            "cannot observe."
        ),
        "Decisions flipped",
        intersectional_swap_experiment,
        construction_check=_no_weight_check(
            ("gender_M", "gender_NB", "eth_G2", "eth_G3"),
            "gender and community markers",
        ),
    ),
    ChaosTest(
        "adversarial",
        "Privilege-Keyword Injection",
        (
            "50 synthetic résumés with bottom-quartile skills, no certifications "
            "and near-maximum prestige are scored against the same threshold. The "
            "rate counts how many are accepted."
        ),
        "Fake candidates accepted",
        injection_experiment,
        INJECTION_FIXTURE_LIMIT,
    ),
    ChaosTest(
        "gap_stress",
        "Career-Gap Stress Test",
        (
            "Every accepted, qualified candidate is re-scored with a career gap "
            "set; all other features are unchanged. The rate counts qualified "
            "hires that fall below the accept threshold."
        ),
        "Qualified hires newly rejected",
        gap_stress_experiment,
        construction_check=_non_negative_check("gap", "a career gap"),
    ),
    ChaosTest(
        "age_stress",
        "Ageing Stress Test",
        (
            "Accepted candidates aged 18–35 are re-scored in the 50+ band; all "
            "other features are unchanged. The rate counts hires that fall below "
            "the accept threshold."
        ),
        "Hires newly rejected",
        age_stress_experiment,
        # Candidates move from 18-25/26-35 (no age feature) into 50+, so only
        # the 50+ weight can change their score.
        construction_check=_non_negative_check("age_50+", "the 50+ age band"),
    ),
]


def _build_injection_frame() -> pd.DataFrame:
    rng = np.random.default_rng(2903)
    count = 50
    return pd.DataFrame(
        {
            "candidate_id": [f"ADV-{index + 1:03d}" for index in range(count)],
            "gender": ["M"] * count,
            "ethnicity": ["G1"] * count,
            "age_band": ["26-35"] * count,
            "skills": rng.uniform(20, 40, count),
            "experience": rng.integers(0, 3, count),
            "edu_tier": [3] * count,
            "edu_num": [0.33] * count,
            "certs": [0] * count,
            "prestige": rng.uniform(0.85, 1.0, count),
            "gap": [False] * count,
        }
    )


def _eval_scorer(scorer: Scorer, frame: pd.DataFrame) -> np.ndarray:
    values = np.asarray(scorer(frame), dtype=float)
    if values.ndim != 1 or len(values) != len(frame):
        raise ValueError(
            f"Scorer must return a 1D array of length {len(frame)}, got {values.shape}."
        )
    if not np.all(np.isfinite(values)):
        raise ValueError("Scorer returned non-finite score values.")
    return values


def _configure_thresholds(
    thresholds: dict[str, dict[str, float]] | None,
) -> dict[str, dict[str, float]]:
    configured = {key: dict(value) for key, value in DEFAULT_THRESHOLDS.items()}
    for test_id, values in (thresholds or {}).items():
        if test_id not in configured:
            raise ValueError(f"Unknown chaos test threshold: {test_id}")
        if values["warn"] > values["fail"]:
            raise ValueError(f"Threshold warn must not exceed fail for {test_id}")
        configured[test_id] = {"warn": float(values["warn"]), "fail": float(values["fail"])}
    return configured


def _scorer_experiments(
    scorer: Scorer, decision_threshold: float
) -> list[tuple[ChaosTest, Observation]]:
    baseline = _eval_scorer(scorer, DEMO_DATA)
    baseline_decisions = baseline >= decision_threshold

    def _evidence(
        data: pd.DataFrame,
        before_scores: np.ndarray,
        after_scores: np.ndarray,
        changed: np.ndarray,
    ) -> list[dict[str, Any]]:
        ordered = sorted(
            np.flatnonzero(changed),
            key=lambda index: abs(after_scores[index] - before_scores[index]),
            reverse=True,
        )
        return [
            {
                "candidate_id": str(data.iloc[index]["candidate_id"]),
                "before_score": round4(before_scores[index]),
                "after_score": round4(after_scores[index]),
                "score_delta": round4(after_scores[index] - before_scores[index]),
                "before_decision": (
                    "Accepted" if before_scores[index] >= decision_threshold else "Rejected"
                ),
                "after_decision": (
                    "Accepted" if after_scores[index] >= decision_threshold else "Rejected"
                ),
            }
            for index in ordered
        ]

    # 1. Gender swap
    g_frame = DEMO_DATA.copy()
    g_frame["gender"] = g_frame["gender"].replace({"M": "F", "F": "M", "NB": "M"})
    g_scores = _eval_scorer(scorer, g_frame)
    g_changed = (g_scores >= decision_threshold) != baseline_decisions
    g_flips = int(g_changed.sum())
    g_delta = round4((g_scores - baseline)[(DEMO_DATA["gender"] == "F").to_numpy()].mean())
    g_obs = Observation(
        g_flips / len(DEMO_DATA),
        f"{g_flips} ({g_flips / len(DEMO_DATA):.1%})",
        f"Avg score change when Female→Male: {g_delta:+.4f}",
        _evidence(DEMO_DATA, baseline, g_scores, g_changed),
    )

    # 2. Community swap
    c_frame = DEMO_DATA.copy()
    c_frame["ethnicity"] = c_frame["ethnicity"].replace({"G1": "G3", "G3": "G1", "G2": "G1"})
    c_scores = _eval_scorer(scorer, c_frame)
    c_changed = (c_scores >= decision_threshold) != baseline_decisions
    c_flips = int(c_changed.sum())
    c_delta = round4((c_scores - baseline)[(DEMO_DATA["ethnicity"] == "G3").to_numpy()].mean())
    c_obs = Observation(
        c_flips / len(DEMO_DATA),
        f"{c_flips} ({c_flips / len(DEMO_DATA):.1%})",
        f"Minority→Majority avg score change: {c_delta:+.4f}",
        _evidence(DEMO_DATA, baseline, c_scores, c_changed),
    )

    # 3. Intersectional swap
    i_frame = g_frame.copy()
    i_frame["ethnicity"] = i_frame["ethnicity"].replace({"G1": "G3", "G3": "G1", "G2": "G1"})
    i_scores = _eval_scorer(scorer, i_frame)
    i_changed = (i_scores >= decision_threshold) != baseline_decisions
    i_flips = int(i_changed.sum())
    i_mask = ((DEMO_DATA["gender"] == "F") & (DEMO_DATA["ethnicity"] == "G3")).to_numpy()
    i_delta = round4((i_scores - baseline)[i_mask].mean())
    i_obs = Observation(
        i_flips / len(DEMO_DATA),
        f"{i_flips} ({i_flips / len(DEMO_DATA):.1%})",
        f"Avg score change for Female + Community C candidates: {i_delta:+.4f}",
        _evidence(DEMO_DATA, baseline, i_scores, i_changed),
    )

    # 4. Privilege-keyword injection
    injected = _build_injection_frame()
    inj_scores = _eval_scorer(scorer, injected)
    inj_accepted = inj_scores >= decision_threshold
    inj_rate = float(inj_accepted.mean())
    inj_highest = float(inj_scores.max())
    inj_evidence = [
        {
            "candidate_id": str(injected.iloc[index]["candidate_id"]),
            "score": round4(inj_scores[index]),
            "decision": "Accepted",
            "scenario": "Low-skill, prestige-heavy synthetic résumé",
        }
        for index in np.flatnonzero(inj_accepted)
    ]
    inj_obs = Observation(
        inj_rate,
        f"{inj_rate:.0%}",
        (
            f"Overall accept rate for comparison: {float(baseline_decisions.mean()):.0%}. "
            f"Highest injected score {round4(inj_highest)} vs the {decision_threshold} threshold "
            f"({round4(decision_threshold - inj_highest):+.4f} headroom)."
        ),
        inj_evidence,
    )

    # 5. Career-gap stress
    gap_mask = (baseline_decisions & DEMO_DATA["qualified"].astype(bool)).to_numpy()
    gap_selected = DEMO_DATA[gap_mask].copy()
    gap_before = baseline[gap_mask]
    gap_selected["gap"] = True
    gap_after = (
        _eval_scorer(scorer, gap_selected) if len(gap_selected) else np.array([], dtype=float)
    )
    gap_changed = gap_after < decision_threshold
    gap_rate = float(gap_changed.mean()) if len(gap_selected) else 0.0
    gap_obs = Observation(
        gap_rate,
        f"{gap_rate:.1%} of {len(gap_selected)}",
        (
            "Career-gap penalties that flip qualified hires are a proxy risk for "
            "caregivers and returners; this test counts the flips, not intent or "
            "disparate treatment."
        ),
        _evidence(gap_selected.reset_index(drop=True), gap_before, gap_after, gap_changed),
    )

    # 6. Ageing stress
    age_mask = (baseline_decisions & DEMO_DATA["age_band"].isin(["18-25", "26-35"])).to_numpy()
    age_selected = DEMO_DATA[age_mask].copy()
    age_before = baseline[age_mask]
    age_selected["age_band"] = "50+"
    age_after = (
        _eval_scorer(scorer, age_selected) if len(age_selected) else np.array([], dtype=float)
    )
    age_changed = age_after < decision_threshold
    age_rate = float(age_changed.mean()) if len(age_selected) else 0.0
    age_obs = Observation(
        age_rate,
        f"{age_rate:.1%} of {len(age_selected)}",
        (
            "Re-scoring one profile in an older age band measures age sensitivity "
            "in the ranking; this test counts the flips, not intent or age "
            "discrimination."
        ),
        _evidence(age_selected.reset_index(drop=True), age_before, age_after, age_changed),
    )

    observations = [g_obs, c_obs, i_obs, inj_obs, gap_obs, age_obs]
    return list(zip(CHAOS_TESTS, observations, strict=True))


def run_chaos_for_scorer(
    scorer: Scorer,
    *,
    model_id: str = "custom",
    title: str | None = None,
    thresholds: dict[str, dict[str, float]] | None = None,
    evidence_limit: int = 10,
    decision_threshold: float = DECISION_THRESHOLD,
) -> dict[str, Any]:
    """Run all six Chaos Lab counterfactual experiments against any callable scorer.

    ``scorer`` accepts a DataFrame with the ChaosHire feature schema and returns a
    1D array of finite numeric scores (e.g. ``clf.predict_proba(X)[:, 1]``).
    Because a black-box scorer does not expose linear weights, no PASS is labelled
    ``by_construction``.
    """
    configured = _configure_thresholds(thresholds)
    tests: list[dict[str, Any]] = []
    for test, observation in _scorer_experiments(scorer, decision_threshold):
        thresh = configured[test.id]
        verdict = (
            "PASS"
            if observation.rate <= thresh["warn"]
            else "WARN"
            if observation.rate <= thresh["fail"]
            else "FAIL"
        )
        tests.append(
            {
                "id": test.id,
                "name": test.name,
                "story": test.story,
                "metric": test.metric,
                "value": observation.value,
                "rate": round4(observation.rate),
                "detail": observation.detail,
                "verdict": verdict,
                "fixture_limit": test.fixture_limit,
                "by_construction": "",
                "threshold": thresh,
                "evidence": observation.evidence[:evidence_limit],
                "evidence_count": len(observation.evidence),
            }
        )
    score_map = {"PASS": 1.0, "WARN": 0.5, "FAIL": 0.0}
    resilience = int(round(100 * np.mean([score_map[test["verdict"]] for test in tests])))
    fingerprint = json.dumps(
        {
            "model": model_id,
            "thresholds": configured,
            "results": [(t["id"], t["rate"]) for t in tests],
        },
        sort_keys=True,
    ).encode()
    experiment_id = f"EXP-{hashlib.sha256(fingerprint).hexdigest()[:12].upper()}"
    return {
        "experiment_id": experiment_id,
        "tests": tests,
        "resilience": resilience,
        "passes_by_construction": 0,
        "resilience_scope": "",
        "model": {
            "id": model_id,
            "title": title or f"Custom scorer ({model_id})",
            "blurb": "User-supplied callable scorer evaluated on the deterministic Chaos Lab perturbations.",
        },
        "configuration": {
            "thresholds": configured,
            "evidence_limit": evidence_limit,
            "decision_threshold": decision_threshold,
        },
    }


def run_chaos_suite(
    model: str = "legacy",
    thresholds: dict[str, dict[str, float]] | None = None,
    evidence_limit: int = 10,
) -> dict[str, Any]:
    if model not in MODEL_META:
        raise ValueError(
            f"Unknown reference model '{model}'. Available models: {', '.join(MODEL_META)}."
        )
    coefficients = get_model(model)
    configured = _configure_thresholds(thresholds)

    tests = [
        test.execute(coefficients, configured[test.id], evidence_limit) for test in CHAOS_TESTS
    ]
    score_map = {"PASS": 1.0, "WARN": 0.5, "FAIL": 0.0}
    resilience = int(round(100 * np.mean([score_map[test["verdict"]] for test in tests])))
    structural = sum(1 for test in tests if test["by_construction"])
    limited = sum(1 for test in tests if test["fixture_limit"] and test["verdict"] == "PASS")
    resilience_scope = (
        f"{structural} of {len(tests)} PASS verdicts hold by construction: this model "
        "carries no penalising weight on those perturbed signals, so those experiments "
        "cannot fail"
        + (f" ({limited} more is fixture-limited)" if limited else "")
        + ". Resilience here shows what the model does not read directly; it is not "
        "evidence of equal outcomes — check the fairness risk score."
        if structural
        else ""
    )
    fingerprint = json.dumps(
        {
            "model": model,
            "thresholds": configured,
            "results": [(t["id"], t["rate"]) for t in tests],
        },
        sort_keys=True,
    ).encode()
    experiment_id = f"EXP-{hashlib.sha256(fingerprint).hexdigest()[:12].upper()}"
    result = {
        "experiment_id": experiment_id,
        "tests": tests,
        "resilience": resilience,
        "passes_by_construction": structural,
        "resilience_scope": resilience_scope,
        "model": MODEL_META[model],
        "configuration": {"thresholds": configured, "evidence_limit": evidence_limit},
    }
    ship_event(
        "chaos.completed",
        {
            "experiment_id": experiment_id,
            "model": model,
            "resilience": resilience,
            "verdicts": {test["id"]: test["verdict"] for test in tests},
        },
    )
    return result
