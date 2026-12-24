"""Evidence-grounded, tool-calling AI fairness investigator with full audit logging.

Unlike the legacy single-shot rules summary in :mod:`chaoshire.agent`, this
module runs a bounded multi-step investigation over ChaosHire's **read-only**
evaluation and Knowledge Graph tools:

* **Default offline provider (:class:`DeterministicGroundedProvider`):**
  zero external network calls, zero API keys, 100% deterministic — executes
  real ChaosHire tools and emits citation-verified claims.
* **Optional remote LLM provider (:class:`OpenAICompatibleProvider`):**
  activated only when the operator explicitly supplies
  ``CHAOSHIRE_LLM_BASE_URL``, ``CHAOSHIRE_LLM_API_KEY``, and
  ``CHAOSHIRE_LLM_MODEL``. Enforces HTTPS, bounded timeouts, and bounded
  response sizes; never logs or echoes credentials.
* **Programmatic citation verifier (:func:`validate_grounded_claims`):**
  every claim MUST reference a real ``tool_call_id`` executed in the session
  *and* a JSON Pointer ``evidence_path`` that resolves inside that tool's
  output. Uncited or fabricated claims are rejected before returning.
* **Immutable audit trail:** every session logs
  ``agent.investigation.started``, one ``agent.tool.called`` per tool call,
  and ``agent.investigation.completed`` to the SHA-256 hash-chained ledger in
  :mod:`chaoshire.audit_log`.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from typing import Any, Protocol
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from .audit_log import record_event
from .chaos import run_chaos_suite
from .explain import shap_explanation
from .knowledge_graph import discover_proxy_paths, extract_subgraph
from .metrics import audit
from .models import MODEL_META, build_decisions, get_model
from .services import THRESHOLD_CONTRAST_STATUTE, mitigate

TOOL_CATALOG: tuple[dict[str, str], ...] = (
    {
        "name": "get_fairness_audit",
        "description": "Compute group-fairness metrics, CIs, and Fairness Risk Score for a model.",
        "access": "read_only",
    },
    {
        "name": "run_chaos_suite",
        "description": "Run all six counterfactual and stress tests against a reference model.",
        "access": "read_only",
    },
    {
        "name": "discover_proxy_paths",
        "description": "Traverse the Fairness Knowledge Graph for direct and multi-hop proxy paths.",
        "access": "read_only",
    },
    {
        "name": "extract_graph_context",
        "description": "Extract a bounded GraphRAG neighborhood around a model or regulatory node.",
        "access": "read_only",
    },
    {
        "name": "simulate_lawful_mitigation",
        "description": (
            "Simulate blind screening and proxy removal; per-group threshold calibration "
            f"is refused under {THRESHOLD_CONTRAST_STATUTE}."
        ),
        "access": "read_only",
    },
    {
        "name": "explain_candidate_shap",
        "description": "Return SHAP-compatible feature attributions for one synthetic candidate.",
        "access": "read_only",
    },
)


def _execute_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Dispatch strictly allowlisted, read-only ChaosHire tools."""
    if name == "get_fairness_audit":
        model = str(args.get("model", "legacy"))
        return {"model": model, **audit(build_decisions(get_model(model)))}
    if name == "run_chaos_suite":
        model = str(args.get("model", "legacy"))
        return run_chaos_suite(model, evidence_limit=int(args.get("evidence_limit", 0)))
    if name == "discover_proxy_paths":
        model = str(args.get("model", "legacy"))
        return discover_proxy_paths(
            model,
            max_hops=int(args.get("max_hops", 3)),
            min_risk=float(args.get("min_risk", 0.01)),
        )
    if name == "extract_graph_context":
        model = str(args.get("model", "legacy"))
        center_id = str(args.get("center_id", f"model:{model}"))
        return extract_subgraph(model, center_id=center_id, hops=int(args.get("hops", 1)))
    if name == "simulate_lawful_mitigation":
        requested = list(args.get("strategies", ["blind", "proxy"]))
        if "calibrate" in requested:
            raise ValueError(
                f"Per-group threshold calibration is prohibited under {THRESHOLD_CONTRAST_STATUTE}."
            )
        return mitigate(requested)
    if name == "explain_candidate_shap":
        return shap_explanation(
            str(args.get("candidate_id", "C-1046")),
            str(args.get("model", "legacy")),
        )
    raise ValueError(f"Tool '{name}' is not in the read-only investigator catalog.")


def _resolve_json_pointer(document: Any, pointer: str) -> tuple[bool, Any]:
    """Resolve an RFC 6901 JSON Pointer inside a tool result."""
    if not isinstance(pointer, str) or not pointer.startswith("/"):
        return False, None
    current: Any = document
    for raw_token in pointer.lstrip("/").split("/"):
        token = raw_token.replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and token in current:
            current = current[token]
        elif isinstance(current, list) and token.isdigit():
            index = int(token)
            if 0 <= index < len(current):
                current = current[index]
            else:
                return False, None
        else:
            return False, None
    return True, current


def validate_grounded_claims(
    claims: list[dict[str, Any]],
    tool_outputs: dict[str, Any],
) -> dict[str, Any]:
    """Verify every claim cites a real tool call and resolvable JSON Pointer."""
    verified: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []

    for claim in claims:
        if not isinstance(claim, dict):
            rejected.append({"claim": claim, "reason": "Claim must be an object."})
            continue
        call_id = str(claim.get("tool_call_id") or "")
        path = str(claim.get("evidence_path") or "")
        statement = str(claim.get("statement") or "").strip()
        if not statement:
            rejected.append({"claim": claim, "reason": "Claim statement is empty."})
            continue
        if call_id not in tool_outputs:
            rejected.append(
                {
                    "claim": claim,
                    "reason": f"Unknown tool_call_id '{call_id}' (not executed in this session).",
                }
            )
            continue
        found, value = _resolve_json_pointer(tool_outputs[call_id], path)
        if not found:
            rejected.append(
                {
                    "claim": claim,
                    "reason": f"Evidence path '{path}' did not resolve in '{call_id}' output.",
                }
            )
            continue
        verified.append(
            {
                "statement": statement,
                "tool_call_id": call_id,
                "evidence_path": path,
                "evidence_value": value,
                "verified": True,
            }
        )

    return {
        "verified_claims": verified,
        "rejected_claims": rejected,
        "verified_count": len(verified),
        "rejected_count": len(rejected),
        "all_claims_grounded": len(rejected) == 0 and len(verified) > 0,
    }


class AgentProvider(Protocol):
    """Pluggable reasoning backend that produces claims over executed tool outputs."""

    provider_name: str
    external_ai: bool

    def plan_tools(
        self, model: str, question: str, *, include_mitigation: bool
    ) -> list[tuple[str, dict[str, Any]]]: ...

    def synthesize(
        self,
        model: str,
        question: str,
        trace: list[dict[str, Any]],
        outputs: dict[str, Any],
    ) -> list[dict[str, Any]]: ...


class DeterministicGroundedProvider:
    """Offline, zero-key provider that runs a full evidence-backed investigation."""

    provider_name = "deterministic-grounded-v1"
    external_ai = False

    def plan_tools(
        self,
        model: str,
        question: str,
        *,
        include_mitigation: bool,
    ) -> list[tuple[str, dict[str, Any]]]:
        plan: list[tuple[str, dict[str, Any]]] = [
            ("get_fairness_audit", {"model": model}),
            ("run_chaos_suite", {"model": model, "evidence_limit": 0}),
            ("discover_proxy_paths", {"model": model, "max_hops": 3, "min_risk": 0.01}),
            ("extract_graph_context", {"model": model, "center_id": f"model:{model}", "hops": 1}),
        ]
        if include_mitigation:
            plan.append(("simulate_lawful_mitigation", {"strategies": ["blind", "proxy"]}))
        if "shap" in question.lower() or "c-" in question.lower():
            plan.append(("explain_candidate_shap", {"model": model, "candidate_id": "C-1046"}))
        return plan

    def synthesize(
        self,
        model: str,
        question: str,
        trace: list[dict[str, Any]],
        outputs: dict[str, Any],
    ) -> list[dict[str, Any]]:
        by_name = {entry["tool"]: entry["tool_call_id"] for entry in trace}
        claims: list[dict[str, Any]] = []

        if "get_fairness_audit" in by_name:
            cid = by_name["get_fairness_audit"]
            cert = outputs[cid]["certificate"]
            claims.append(
                {
                    "statement": (
                        f"Model '{model}' achieves Fairness Risk Score {cert['total']}/{cert['grade']} "
                        f"on the {cert['available_points']}-point measured scale."
                    ),
                    "tool_call_id": cid,
                    "evidence_path": "/certificate/total",
                }
            )
            claims.append(
                {
                    "statement": f"Overall selection rate on the synthetic fixture is {outputs[cid]['stats']['accept_rate']:.4f}.",
                    "tool_call_id": cid,
                    "evidence_path": "/stats/accept_rate",
                }
            )

        if "run_chaos_suite" in by_name:
            cid = by_name["run_chaos_suite"]
            res = outputs[cid]
            claims.append(
                {
                    "statement": (
                        f"Chaos Lab resilience score is {res['resilience']}/100 across "
                        f"{len(res['tests'])} counterfactual and stress tests "
                        f"({res['passes_by_construction']} pass(es) by construction)."
                    ),
                    "tool_call_id": cid,
                    "evidence_path": "/resilience",
                }
            )

        if "discover_proxy_paths" in by_name:
            cid = by_name["discover_proxy_paths"]
            pg = outputs[cid]
            claims.append(
                {
                    "statement": (
                        f"Knowledge Graph traversal found {pg['direct_protected_paths']} direct protected "
                        f"path(s) and {pg['indirect_proxy_paths']} indirect proxy path(s) within {pg['max_hops']} hops."
                    ),
                    "tool_call_id": cid,
                    "evidence_path": "/path_count",
                }
            )

        if "extract_graph_context" in by_name:
            cid = by_name["extract_graph_context"]
            sub = outputs[cid]
            claims.append(
                {
                    "statement": sub["context_summary"],
                    "tool_call_id": cid,
                    "evidence_path": "/node_count",
                }
            )

        if "simulate_lawful_mitigation" in by_name:
            cid = by_name["simulate_lawful_mitigation"]
            mit = outputs[cid]
            after_cert = mit["after"]["certificate"]
            claims.append(
                {
                    "statement": (
                        f"Lawful mitigation simulation (blind screening + proxy removal) moves "
                        f"the legacy fixture to {after_cert['total']}/{after_cert['grade']}; "
                        f"per-group threshold calibration remains excluded under {THRESHOLD_CONTRAST_STATUTE}."
                    ),
                    "tool_call_id": cid,
                    "evidence_path": "/after/certificate/total",
                }
            )

        if "explain_candidate_shap" in by_name:
            cid = by_name["explain_candidate_shap"]
            shap_res = outputs[cid]
            claims.append(
                {
                    "statement": (
                        f"SHAP-compatible attribution for {shap_res['candidate_id']} yields "
                        f"raw score {shap_res['output']:.4f}."
                    ),
                    "tool_call_id": cid,
                    "evidence_path": "/output",
                }
            )

        return claims


def _validate_llm_endpoint(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    parts = urlsplit(cleaned)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValueError("CHAOSHIRE_LLM_BASE_URL must be a credential-free HTTPS URL.")
    return cleaned


class OpenAICompatibleProvider:
    """Opt-in remote LLM synthesizer with HTTPS enforcement and bounded responses."""

    external_ai = True

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_seconds: float = 20.0,
        transport: Any = None,
    ) -> None:
        self.base_url = _validate_llm_endpoint(base_url)
        if not api_key.strip() or not model.strip():
            raise ValueError("LLM API key and model name must be non-empty.")
        self._api_key = api_key.strip()
        self.model = model.strip()
        self.timeout_seconds = timeout_seconds
        self.transport = transport
        self.provider_name = f"openai-compatible:{self.model}"
        self._fallback = DeterministicGroundedProvider()

    def plan_tools(
        self,
        model: str,
        question: str,
        *,
        include_mitigation: bool,
    ) -> list[tuple[str, dict[str, Any]]]:
        return self._fallback.plan_tools(model, question, include_mitigation=include_mitigation)

    def synthesize(
        self,
        model: str,
        question: str,
        trace: list[dict[str, Any]],
        outputs: dict[str, Any],
    ) -> list[dict[str, Any]]:
        compact = {
            entry["tool_call_id"]: {
                "tool": entry["tool"],
                "summary_keys": list(outputs[entry["tool_call_id"]].keys()),
            }
            for entry in trace
        }
        prompt = (
            'Return ONLY a JSON object {"claims": [{"statement": str, '
            '"tool_call_id": str, "evidence_path": str}]}. '
            f"Question: {question}\nModel: {model}\nExecuted tools: {json.dumps(compact)}"
        )
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.0,
        }
        with httpx.Client(
            timeout=self.timeout_seconds, transport=self.transport, follow_redirects=False
        ) as client:
            response = client.post(
                f"{self.base_url}/chat/completions", headers=headers, json=payload
            )
            response.raise_for_status()
            data = response.json()
        content = data["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        claims = parsed.get("claims")
        if not isinstance(claims, list):
            raise ValueError("LLM response did not contain a 'claims' list.")
        return claims


def default_provider() -> AgentProvider:
    """Return the opt-in remote LLM provider if configured, else offline deterministic."""
    base_url = (os.getenv("CHAOSHIRE_LLM_BASE_URL") or "").strip()
    api_key = (os.getenv("CHAOSHIRE_LLM_API_KEY") or "").strip()
    llm_model = (os.getenv("CHAOSHIRE_LLM_MODEL") or "").strip()
    if base_url and api_key and llm_model:
        return OpenAICompatibleProvider(base_url=base_url, api_key=api_key, model=llm_model)
    return DeterministicGroundedProvider()


def investigate_model(
    model: str = "legacy",
    question: str = "Identify key fairness risks, proxy paths, and lawful mitigations.",
    *,
    include_mitigation: bool = True,
    request_id: str | None = None,
    provider: AgentProvider | None = None,
    tool_runner: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute an audited, citation-verified multi-step fairness investigation."""
    if model not in MODEL_META:
        raise ValueError(
            f"Unknown reference model '{model}'. Available models: {', '.join(MODEL_META)}."
        )
    active_provider = provider or default_provider()
    execute = tool_runner or _execute_tool
    session_id = f"INV-{uuid4().hex[:12].upper()}"
    event_ids: list[str] = []

    started = record_event(
        action="agent.investigation.started",
        actor_type="agent",
        actor_id=active_provider.provider_name,
        resource_id=session_id,
        request_id=request_id,
        inputs={"model": model, "question": question, "include_mitigation": include_mitigation},
        outputs={"session_id": session_id},
        details={"model": model, "external_ai": active_provider.external_ai},
    )
    event_ids.append(started["event_id"])

    planned = active_provider.plan_tools(model, question, include_mitigation=include_mitigation)
    trace: list[dict[str, Any]] = []
    outputs: dict[str, Any] = {}

    for index, (tool_name, tool_args) in enumerate(planned, start=1):
        call_id = f"CALL-{index:02d}"
        t0 = time.perf_counter()
        result = execute(tool_name, tool_args)
        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        outputs[call_id] = result
        trace.append(
            {
                "tool_call_id": call_id,
                "tool": tool_name,
                "arguments": tool_args,
                "duration_ms": duration_ms,
                "output_keys": sorted(result.keys()) if isinstance(result, dict) else [],
            }
        )
        tool_event = record_event(
            action="agent.tool.called",
            actor_type="agent",
            actor_id=active_provider.provider_name,
            resource_id=session_id,
            request_id=request_id,
            inputs={"tool_call_id": call_id, "tool": tool_name, "arguments": tool_args},
            outputs=result,
            details={"tool_call_id": call_id, "tool": tool_name, "duration_ms": duration_ms},
        )
        event_ids.append(tool_event["event_id"])

    raw_claims = active_provider.synthesize(model, question, trace, outputs)
    grounding = validate_grounded_claims(raw_claims, outputs)

    audit_call = next((t["tool_call_id"] for t in trace if t["tool"] == "get_fairness_audit"), None)
    chaos_call = next((t["tool_call_id"] for t in trace if t["tool"] == "run_chaos_suite"), None)
    cert_total = outputs[audit_call]["certificate"]["total"] if audit_call else 100
    resilience = outputs[chaos_call]["resilience"] if chaos_call else 100
    disposition = (
        "BLOCK_AND_REVIEW"
        if cert_total < 75 or resilience < 80
        else "MONITOR"
        if grounding["all_claims_grounded"]
        else "REVIEW"
    )

    completed = record_event(
        action="agent.investigation.completed",
        actor_type="agent",
        actor_id=active_provider.provider_name,
        resource_id=session_id,
        request_id=request_id,
        inputs={"session_id": session_id, "tool_calls": len(trace)},
        outputs={
            "disposition": disposition,
            "verified_claims": grounding["verified_count"],
            "rejected_claims": grounding["rejected_count"],
            "all_claims_grounded": grounding["all_claims_grounded"],
        },
        details={
            "model": model,
            "disposition": disposition,
            "all_claims_grounded": grounding["all_claims_grounded"],
        },
    )
    event_ids.append(completed["event_id"])

    return {
        "session_id": session_id,
        "model": model,
        "question": question,
        "provider": {
            "name": active_provider.provider_name,
            "external_ai": active_provider.external_ai,
        },
        "policy_enforced": {
            "read_only_tools_only": True,
            "per_group_thresholds_blocked": True,
            "statute": THRESHOLD_CONTRAST_STATUTE,
        },
        "disposition": disposition,
        "tool_catalog": list(TOOL_CATALOG),
        "tool_trace": trace,
        "grounding": grounding,
        "audit_event_ids": event_ids,
        "limitations": [
            (
                "Default provider runs deterministic tool planning and synthesis with no external "
                "LLM call; opt-in remote LLM mode requires operator-configured HTTPS credentials."
            ),
            "Every returned claim is programmatically checked against executed tool outputs.",
            "Decision support only — not legal advice or proof of unlawful discrimination.",
        ],
    }
