"""FastAPI route layer for ChaosHire."""

import asyncio
import logging
import os
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .adapters import adapter_catalog, find_remote_adapter, remote_adapters_from_env
from .agent import review_audit
from .audit_access import new_audit_access_token
from .audit_log import list_events as list_audit_log_events
from .audit_log import record_event as record_audit_event
from .audit_log import verify_chain as verify_audit_log_chain
from .build_info import SERVICE_WORKER_CACHE, build_info
from .chaos import run_chaos_suite
from .config import FAIRNESS_THRESHOLDS
from .decisions import normalise_decisions
from .demo import guided_demo
from .evidence import build_evidence_bundle, verify_evidence_bundle
from .explain import shap_batch, shap_explanation
from .knowledge_graph import build_fairness_graph, discover_proxy_paths, extract_subgraph
from .llm_agent import investigate_model
from .loghook import log_shipping_status, shutdown_log_shipping, webhook_enabled
from .loghook import ship as ship_event
from .metrics import audit
from .models import (
    BIAS_FEATURES,
    FEATURE_DESCRIPTIONS,
    FEATURE_LABELS,
    MODEL_META,
    build_decisions,
    get_model,
)
from .pdf_reporting import render_pdf_report
from .platform import (
    LIMITER,
    LIMITER_SCOPE,
    OPERATIONS,
    RequestBodyLimitMiddleware,
    WriteAccess,
    anonymous_appeals_per_minute,
    anonymous_uploads_published,
    anonymous_writes_allowed,
    audit_history_durable,
    blueprint_drift,
    client_key,
    configured_api_key,
    describe_client,
    disclose_write_posture,
    ensure_package_logging,
    is_operator_request,
    platform_middleware,
    private_mode_enabled,
    process_worker_count,
    public_write_posture,
    rate_limit_per_minute,
    require_audit_access,
    require_operator,
    require_private_data_access,
    require_write_access,
    running_on_render,
    trust_forwarded_for,
    write_posture,
    write_rate_limit_per_minute,
)
from .quality import compare_models, evaluate_audit_drift, evaluate_fairness_gate
from .reporting import render_html_report
from .repository import (
    delete_audit,
    get_audit,
    initialise_database,
    list_audits,
    update_audit_access_digest,
)
from .repository_postgres import close_pools
from .schemas import (
    AgentReviewRequest,
    AppealRequest,
    ChaosRunRequest,
    ConnectorAuditRequest,
    EvidenceVerifyRequest,
    FairnessGateRequest,
    InvestigateRequest,
    MitigationRequest,
    ShapBatchRequest,
    SitePageView,
    UploadRequest,
)
from .services import (
    candidate_decision,
    create_appeal,
    explain_candidate,
    filtered_candidates,
    list_appeals,
    mitigate,
    sample_csv,
    upload_decisions,
    uploaded_audit,
)
from .site import SITE_ANALYTICS, css_version, html_version, js_version, public_origin, site_html
from .state import UPLOADED, UPLOADED_LOCK

#: Upstream failure detail is logged, never echoed into a response body.
logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent / "web"
STATIC_DIR = WEB_DIR / "static"
STATIC_CSS = STATIC_DIR / "chaoshire.css"
STATIC_JS = STATIC_DIR / "chaoshire.js"
ICON_FILES = ("icon-192.png", "icon-512.png", "icon-maskable-512.png", "favicon-32.png")
FONT_FILES = ("besley-latin.woff2",)
FAVICON = STATIC_DIR / "icons" / "favicon.ico"
SOCIAL_PREVIEW = STATIC_DIR / "social-preview.png"
# Constant lookup table: request strings select an entry but never become part
# of a filesystem path, which keeps the icon route free of path-injection taint.
ICON_PATHS: dict[str, Path] = {name: STATIC_DIR / "icons" / name for name in ICON_FILES}
FONT_PATHS: dict[str, Path] = {name: STATIC_DIR / "fonts" / name for name in FONT_FILES}
DATASETS = ("demo", "uploaded")


def require_known_model(
    model: str = Query("legacy", description="Reference model identifier."),
) -> str:
    """Reject unknown model identifiers instead of silently substituting one."""
    if model not in MODEL_META:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown reference model '{model}'. Available models: {', '.join(MODEL_META)}.",
        )
    return model


def require_known_dataset(
    dataset: str = Query(
        "demo", description="'demo' for reference fixtures, 'uploaded' for a CSV audit."
    ),
) -> str:
    if dataset not in DATASETS:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown dataset '{dataset}'. Available datasets: {', '.join(DATASETS)}.",
        )
    return dataset


ModelQuery = Annotated[str, Depends(require_known_model)]
DatasetQuery = Annotated[str, Depends(require_known_dataset)]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Log the resolved write posture once at boot, before serving requests.

    The line an operator greps for in the Render log stream to confirm the
    deployment started with the intended configuration. Env-derived booleans
    reach the log only through a ternary that produces a string literal —
    CodeQL's clear-text-logging query treats a bound env-bool as taint, but
    not ``"true" if flag else "false"``. The key itself never reaches the log.
    """
    from .state import appeals_capacity

    ensure_package_logging(logger)
    logger.info(
        "chaoshire %s resolved write posture: private_mode=%s api_key_configured=%s "
        "anonymous_writes_allowed=%s anonymous_uploads_published=%s "
        "rate_limit_per_minute=%s write_rate_limit_per_minute=%s "
        "appeals_capacity=%s trusted_proxy_headers=%s rate_limit_bucketing=%s "
        "limiter_scope=%s audit_history_durable=%s disclose_write_posture=%s "
        "blueprint_drift=%s worker_count=%s",
        __version__,
        "true" if private_mode_enabled() else "false",
        "true" if configured_api_key() is not None else "false",
        "true" if anonymous_writes_allowed() else "false",
        "true" if anonymous_uploads_published() else "false",
        rate_limit_per_minute(),
        write_rate_limit_per_minute(),
        appeals_capacity(),
        "true" if trust_forwarded_for() else "false",
        "per-client-ip" if trust_forwarded_for() else "shared-per-instance",
        LIMITER_SCOPE,
        "true" if audit_history_durable() else "false",
        "true" if disclose_write_posture() else "false",
        "none" if not blueprint_drift() else "present",
        process_worker_count(),
    )
    if blueprint_drift():
        logger.warning("chaoshire blueprint drift detected versus render.yaml")
    if process_worker_count() > 1:
        logger.warning(
            "chaoshire in-memory rate limiter is process-local; multiple workers multiply budgets"
        )
    if not audit_history_durable():
        logger.warning(
            "chaoshire audit history is ephemeral on this deployment "
            "(CHAOSHIRE_AUDIT_HISTORY_DURABLE is unset)"
        )
    if webhook_enabled():
        logger.info("chaoshire log-shipping webhook configured")
    if running_on_render() or os.getenv("CHAOSHIRE_PREWARM_DEMO") == "1":

        def _prewarm_demo() -> None:
            try:
                guided_demo()
            except Exception:
                logger.warning("guided demo background prewarm failed", exc_info=True)

        threading.Thread(
            target=_prewarm_demo,
            name="chaoshire-demo-prewarm",
            daemon=True,
        ).start()
    try:
        yield
    finally:
        await asyncio.to_thread(shutdown_log_shipping)
        await asyncio.to_thread(close_pools)


app = FastAPI(
    title="ChaosHire API",
    version=__version__,
    description=(
        "Fairness auditing, controlled counterfactual stress tests, explanations, "
        "mitigation simulations, and candidate appeals for automated hiring decisions."
    ),
    lifespan=lifespan,
)
# Compress the HTML shell, content-versioned assets, and larger JSON payloads.
app.add_middleware(GZipMiddleware, minimum_size=1000)
app.add_middleware(RequestBodyLimitMiddleware)
app.middleware("http")(platform_middleware)


@app.exception_handler(StarletteHTTPException)
async def browser_not_found(request: Request, error: StarletteHTTPException) -> Response:
    """Friendly HTML for browser navigation; preserve JSON errors for API clients."""
    if (
        error.status_code == 404
        and "text/html" in request.headers.get("accept", "")
        and not request.url.path.startswith("/api/")
    ):
        return HTMLResponse(
            site_html("404.html"),
            status_code=404,
            headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"},
        )
    return await http_exception_handler(request, error)


@app.get("/api/health", tags=["system"])
def health() -> dict[str, str]:
    return {"status": "ok", "service": "ChaosHire"}


@app.head("/api/health", include_in_schema=False)
def health_head() -> dict[str, str]:
    return health()


@app.get("/api/live", tags=["system"])
def liveness() -> dict[str, str]:
    return {"status": "alive"}


@app.head("/api/live", include_in_schema=False)
def liveness_head() -> dict[str, str]:
    return liveness()


@app.get("/api/ready", tags=["system"])
def readiness() -> dict[str, str]:
    try:
        initialise_database()
    except Exception as error:
        raise HTTPException(status_code=503, detail="Audit repository is unavailable.") from error
    return {"status": "ready", "database": "available"}


@app.head("/api/ready", include_in_schema=False)
def readiness_head() -> dict[str, str]:
    return readiness()


@app.get("/api/metrics", tags=["system"])
def operational_metrics() -> dict:
    return OPERATIONS.snapshot()


@app.get("/api/ops/metrics", tags=["system"], dependencies=[Depends(require_operator)])
def operator_resource_metrics() -> dict:
    """Bounded-resource telemetry without URLs, credentials or client identities."""
    return {
        **OPERATIONS.snapshot(),
        "rate_limiter": LIMITER.snapshot(),
        "log_shipping": log_shipping_status(),
    }


@app.get("/api/ops/posture", tags=["system"], dependencies=[Depends(require_operator)])
def operator_posture() -> dict:
    """Full write posture, including fields ``/api/meta`` may redact."""
    return write_posture()


@app.get("/api/ops/whoami", tags=["system"], dependencies=[Depends(require_operator)])
def operator_whoami(request: Request) -> dict:
    """How this request is bucketed — proves the left-most-XFF rule live."""
    return describe_client(request)


@app.get("/api/ops/analytics", tags=["system"], dependencies=[Depends(require_operator)])
def operator_analytics() -> dict[str, object]:
    """Anonymous aggregate page counts; only an operator can read them."""
    return SITE_ANALYTICS.snapshot()


@app.get("/api/ops/audit-log", tags=["system"], dependencies=[Depends(require_operator)])
def operator_audit_log(
    limit: int = Query(50, ge=1, le=200),
    action: str | None = Query(default=None, max_length=80),
    resource_id: str | None = Query(default=None, max_length=100),
) -> dict[str, Any]:
    """Read newest-first entries from the SHA-256 hash-chained audit ledger."""
    events = list_audit_log_events(limit, action=action, resource_id=resource_id)
    return {"events": events, "count": len(events)}


@app.post("/api/ops/audit-log/verify", tags=["system"], dependencies=[Depends(require_operator)])
def operator_verify_audit_log() -> dict[str, Any]:
    """Verify cryptographic hash-chain integrity across the entire audit ledger."""
    return verify_audit_log_chain()


@app.get("/manifest.webmanifest", include_in_schema=False)
def web_manifest() -> JSONResponse:
    return JSONResponse(
        {
            "name": "ChaosHire Fairness Auditor",
            "short_name": "ChaosHire",
            "id": "/",
            "start_url": "/",
            "scope": "/",
            "display": "standalone",
            "background_color": "#1c1714",
            "theme_color": "#1c1714",
            "description": "Evidence-grounded chaos testing for hiring-model fairness.",
            "icons": [
                {
                    "src": "/icons/icon-192.png",
                    "sizes": "192x192",
                    "type": "image/png",
                    "purpose": "any",
                },
                {
                    "src": "/icons/icon-512.png",
                    "sizes": "512x512",
                    "type": "image/png",
                    "purpose": "any",
                },
                {
                    "src": "/icons/icon-maskable-512.png",
                    "sizes": "512x512",
                    "type": "image/png",
                    "purpose": "maskable",
                },
            ],
        },
        media_type="application/manifest+json",
    )


@app.get("/static/chaoshire.css", include_in_schema=False)
def static_css(request: Request) -> Response:
    """Cache the content-hashed CSS indefinitely, but revalidate unversioned URLs."""
    version = request.query_params.get("v")
    cache = "public, max-age=31536000, immutable" if version == css_version() else "no-cache"
    return Response(
        STATIC_CSS.read_bytes(),
        media_type="text/css",
        headers={"Cache-Control": cache},
    )


@app.get("/static/chaoshire.js", include_in_schema=False)
def static_js(request: Request) -> Response:
    """Serve dashboard behavior separately from markup, with a content-hashed URL."""
    version = request.query_params.get("v")
    cache = "public, max-age=31536000, immutable" if version == js_version() else "no-cache"
    return Response(
        STATIC_JS.read_bytes(),
        media_type="application/javascript",
        headers={"Cache-Control": cache},
    )


@app.get("/static/fonts/{name}", include_in_schema=False)
def static_font(name: str) -> Response:
    """Serve the self-hosted heading face. CSP default-src 'self' blocks CDNs."""
    font_path = FONT_PATHS.get(name)
    if font_path is None or not font_path.is_file():
        raise HTTPException(status_code=404, detail="Font not found.")
    return Response(
        font_path.read_bytes(),
        media_type="font/woff2",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/icons/{name}", include_in_schema=False)
def app_icon(name: str) -> Response:
    icon_path = ICON_PATHS.get(name)
    if icon_path is None:
        raise HTTPException(status_code=404, detail="Icon not found.")
    return Response(
        icon_path.read_bytes(),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    return Response(
        FAVICON.read_bytes(),
        media_type="image/x-icon",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/social-preview.png", include_in_schema=False)
def social_preview() -> Response:
    return Response(
        SOCIAL_PREVIEW.read_bytes(),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/service-worker.js", include_in_schema=False)
def service_worker() -> Response:
    # The cache name is derived from the package version so a release cannot ship
    # a service worker that keeps serving the previous version's precached shell.
    script = (
        """const CACHE='__CACHE_NAME__';
const PAGES=['/','/privacy','/terms','/manifest.webmanifest','/static/chaoshire.css?v=__CSS_VERSION__','/static/chaoshire.js?v=__JS_VERSION__','/static/fonts/besley-latin.woff2','/icons/icon-192.png','/icons/icon-512.png','/icons/favicon-32.png'];
self.addEventListener('install',e=>e.waitUntil(Promise.all([caches.open(CACHE).then(c=>c.addAll(PAGES)),self.skipWaiting()])));
self.addEventListener('activate',e=>e.waitUntil(Promise.all([caches.keys().then(k=>Promise.all(k.filter(x=>x!==CACHE).map(x=>caches.delete(x)))),self.clients.claim()])));
self.addEventListener('fetch',e=>{const u=new URL(e.request.url);if(e.request.method!=='GET'||u.origin!==self.location.origin||u.pathname.startsWith('/api/'))return;e.respondWith(fetch(e.request).then(r=>{if(r.ok&&PAGES.includes(u.pathname+u.search)){const x=r.clone();caches.open(CACHE).then(c=>c.put(e.request,x))}return r}).catch(()=>caches.match(e.request)))});""".replace(
            "__CACHE_NAME__",
            f"{SERVICE_WORKER_CACHE}-{css_version()}-{js_version()}-{html_version()}",
        )
        .replace("__CSS_VERSION__", css_version())
        .replace("__JS_VERSION__", js_version())
    )
    return Response(
        script,
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def home(request: Request) -> HTMLResponse:
    # Dashboard behavior lives in a same-origin asset; the nonce policy stays strict.
    return HTMLResponse(
        content=site_html("index.html", request.state.csp_nonce),
        headers={"Cache-Control": "no-cache"},
    )


@app.head("/", include_in_schema=False)
def home_head() -> Response:
    """Uptime monitors that probe ``/`` with HEAD used to get 405."""
    return Response(status_code=200, headers={"Cache-Control": "no-cache"})


@app.get("/privacy", response_class=HTMLResponse, include_in_schema=False)
def privacy_page() -> HTMLResponse:
    return HTMLResponse(site_html("privacy.html"), headers={"Cache-Control": "no-cache"})


@app.get("/terms", response_class=HTMLResponse, include_in_schema=False)
def terms_page() -> HTMLResponse:
    return HTMLResponse(site_html("terms.html"), headers={"Cache-Control": "no-cache"})


@app.head("/privacy", include_in_schema=False)
@app.head("/terms", include_in_schema=False)
def legal_head() -> Response:
    return Response(status_code=200, headers={"Cache-Control": "no-cache"})


@app.get("/robots.txt", response_class=PlainTextResponse, include_in_schema=False)
def robots_txt() -> PlainTextResponse:
    return PlainTextResponse(
        "User-agent: *\nDisallow: /api/\nDisallow: /docs\nDisallow: /openapi.json\n"
        f"Sitemap: {public_origin()}/sitemap.xml\n",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/sitemap.xml", include_in_schema=False)
def sitemap_xml() -> Response:
    origin = public_origin()
    urls = "".join(f"<url><loc>{origin}{path}</loc></url>" for path in ("/", "/privacy", "/terms"))
    return Response(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{urls}</urlset>",
        media_type="application/xml",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.post("/api/analytics/view", status_code=204, include_in_schema=False)
def record_site_view(event: SitePageView, request: Request) -> Response:
    """Count only consented, allowlisted page sections (no visitor payloads)."""
    bucket = f"analytics:{client_key(request)}"
    if not LIMITER.allow(bucket, 30):
        raise HTTPException(status_code=429, detail="Analytics request rate limit exceeded.")
    SITE_ANALYTICS.record(event.page)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@app.get("/api/meta", tags=["system"])
def meta() -> dict:
    return {
        "models": list(MODEL_META.values()),
        "feature_labels": FEATURE_LABELS,
        "feature_desc": FEATURE_DESCRIPTIONS,
        "bias_features": BIAS_FEATURES,
        "thresholds": FAIRNESS_THRESHOLDS,
        "sample_ids": ["C-1046", "C-1208", "C-1213", "C-1000", "C-1001"],
        "platform": public_write_posture(),
        "build": build_info(),
        "log_shipping": log_shipping_status(),
        "schema": (
            "Minimum: one decision column + one group attribute column.\n"
            "Optional: candidate ID and qualification/ground-truth columns. "
            "Column names, favorable values, protected attributes, and minimum group size are configurable."
        ),
    }


@app.get("/api/adapters", tags=["integrations"])
def adapters() -> dict:
    return adapter_catalog()


@app.post(
    "/api/connectors/audit",
    tags=["integrations"],
    dependencies=[Depends(require_write_access)],
)
def audit_remote_connector(request: ConnectorAuditRequest) -> Any:
    """Fetch decisions from an operator-configured remote model and audit them."""
    try:
        adapter = find_remote_adapter(request.model_id)
    except ValueError:
        logger.warning("remote connector configuration is invalid")
        return JSONResponse(
            status_code=503, content={"error": "Remote connector configuration is invalid."}
        )
    if adapter is None:
        return JSONResponse(
            status_code=404,
            content={
                "error": f"No remote connector is configured for '{request.model_id}'.",
                "configured": [configured.model_id for configured in remote_adapters_from_env()],
            },
        )
    try:
        frame = normalise_decisions(
            adapter.decisions(), request.protected_attributes, require_groups=True
        )
        result = audit(frame, attributes=request.protected_attributes)
        description = adapter.describe()
    except Exception as error:
        # Upstream, network, credential, and normalisation failures are a bad
        # gateway, not a ChaosHire server error. The raw exception text can carry
        # the upstream URL, proxy details or a credential-adjacent fragment, so it
        # is omitted from logs as well as responses; keep the failure class only.
        logger.warning("remote model %r audit failed (%s)", request.model_id, type(error).__name__)
        return JSONResponse(
            status_code=502,
            content={
                "error": f"Remote model '{request.model_id}' could not be audited.",
                "reason": type(error).__name__,
            },
        )
    return {"model_id": request.model_id, "adapter": description, "audit": result}


@app.get("/api/demo", tags=["guided demo"])
def demo_story() -> dict:
    return guided_demo()


@app.get("/api/audit", tags=["audit"])
def api_audit(model: ModelQuery, dataset: DatasetQuery, request: Request) -> Any:
    if dataset == "uploaded":
        result = uploaded_audit()
        if "error" in result:
            require_private_data_access(request)
            return JSONResponse(status_code=404, content=result)
        _require_uploaded_access(request, result)
        ship_event(
            "audit.completed",
            {
                "model": model,
                "dataset": dataset,
                "certificate_grade": result.get("certificate", {}).get("grade"),
                "candidates": result.get("stats", {}).get("candidates"),
            },
        )
        return result
    result = {"model": MODEL_META[model], **audit(build_decisions(get_model(model)))}
    ship_event(
        "audit.completed",
        {
            "model": model,
            "dataset": dataset,
            "certificate_grade": result.get("certificate", {}).get("grade"),
            "candidates": result.get("stats", {}).get("candidates"),
        },
    )
    return result


@app.get("/api/chaos", tags=["chaos lab"])
def api_chaos(model: ModelQuery) -> dict:
    return run_chaos_suite(model)


@app.post("/api/chaos/run", tags=["chaos lab"])
def configured_chaos_run(request: ChaosRunRequest) -> dict:
    thresholds = (
        {test_id: values.model_dump() for test_id, values in request.thresholds.items()}
        if request.thresholds
        else None
    )
    try:
        return run_chaos_suite(request.model, thresholds, request.evidence_limit)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@app.get("/api/compare", tags=["continuous fairness"])
def model_comparison(baseline: str = "legacy", candidate: str = "fair") -> dict:
    if baseline not in MODEL_META or candidate not in MODEL_META:
        raise HTTPException(status_code=400, detail="Unknown reference model.")
    return compare_models(baseline, candidate)


@app.post("/api/gate", tags=["continuous fairness"])
def fairness_gate(request: FairnessGateRequest, http_request: Request) -> dict:
    result = evaluate_fairness_gate(**request.model_dump())
    record_audit_event(
        action="gate.evaluated",
        actor_type="operator" if is_operator_request(http_request) else "anonymous",
        actor_id="operator" if is_operator_request(http_request) else "public-client",
        resource_id=f"{request.baseline_model}->{request.candidate_model}",
        request_id=http_request.headers.get("x-request-id"),
        inputs={
            "baseline_model": request.baseline_model,
            "candidate_model": request.candidate_model,
            "minimum_certificate": request.minimum_certificate,
            "minimum_resilience": request.minimum_resilience,
        },
        outputs={"status": result["status"], "passed": result["passed"]},
        details={
            "baseline_model": request.baseline_model,
            "candidate_model": request.candidate_model,
            "status": result["status"],
        },
    )
    return result


@app.get("/api/filtered", tags=["explainability"])
def api_filtered(model: ModelQuery) -> dict:
    return filtered_candidates(model)


@app.get("/api/explain/{candidate_id}", tags=["explainability"])
def api_explain(candidate_id: str, model: ModelQuery) -> Any:
    result = explain_candidate(candidate_id, model)
    if "error" in result:
        return JSONResponse(status_code=404, content=result)
    return result


@app.get("/api/explain/shap/{candidate_id}", tags=["explainability"])
def api_explain_shap(candidate_id: str, model: ModelQuery) -> Any:
    """SHAP-compatible feature-attribution vector for one candidate."""
    result = shap_explanation(candidate_id, model)
    if "error" in result:
        return JSONResponse(status_code=404, content=result)
    return result


@app.post("/api/explain/shap/batch", tags=["explainability"])
def api_explain_shap_batch(request: ShapBatchRequest) -> dict:
    """SHAP-compatible explanations for a list of candidates."""
    return shap_batch(request.candidate_ids, request.model)


@app.get("/api/graph", tags=["knowledge graph"])
def api_graph(model: ModelQuery, include_chaos: bool = Query(True)) -> dict[str, Any]:
    """Return the embedded Fairness Knowledge Graph for a reference model."""
    return build_fairness_graph(model, include_chaos=include_chaos)


@app.get("/api/graph/proxy-paths", tags=["knowledge graph"])
def api_graph_proxy_paths(
    model: ModelQuery,
    max_hops: int = Query(3, ge=1, le=4),
    min_risk: float = Query(0.01, ge=0.0, le=1.0),
) -> dict[str, Any]:
    """Discover weighted multi-hop proxy paths from active features to protected attributes."""
    return discover_proxy_paths(model, max_hops=max_hops, min_risk=min_risk)


@app.get("/api/graph/subgraph/{node_id:path}", tags=["knowledge graph"])
def api_graph_subgraph(
    node_id: str,
    model: ModelQuery,
    hops: int = Query(2, ge=1, le=3),
) -> dict[str, Any]:
    """Extract a bounded GraphRAG neighborhood around one knowledge-graph node."""
    try:
        return extract_subgraph(model, center_id=node_id, hops=hops)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get("/api/candidate/{candidate_id}", tags=["appeals"])
def api_candidate(candidate_id: str) -> Any:
    result = candidate_decision(candidate_id)
    if "error" in result:
        return JSONResponse(status_code=404, content=result)
    return result


@app.post("/api/appeals", tags=["appeals"])
def post_appeal(
    request: AppealRequest,
    access: Annotated[WriteAccess, Depends(require_write_access)],
) -> Any:
    if not access.authenticated:
        limit = anonymous_appeals_per_minute()
        bucket = f"appeal-anon:{access.client}"
        if limit and not LIMITER.allow(bucket, limit):
            raise HTTPException(
                status_code=429,
                detail=(
                    f"Anonymous appeal budget exhausted ({limit} per minute). "
                    "Retry later or authenticate."
                ),
                headers={"Retry-After": str(LIMITER.retry_after(bucket))},
            )
    result = create_appeal(
        request.candidate_id,
        request.message,
        protected=access.authenticated,
    )
    if "error" in result:
        return JSONResponse(status_code=404, content=result)
    return result


@app.get("/api/appeals", tags=["appeals"])
def get_appeals(request: Request) -> dict:
    require_private_data_access(request)
    return list_appeals()


@app.post("/api/mitigate", tags=["mitigation"])
def api_mitigate(request: MitigationRequest) -> Any:
    result = mitigate(
        list(request.strategies),
        threshold_contrast_acknowledged=request.threshold_contrast_acknowledged,
    )
    if "error" in result:
        return JSONResponse(status_code=422, content=result)
    return result


@app.post("/api/upload", tags=["audit"])
def api_upload(
    request: UploadRequest,
    http_request: Request,
    access: Annotated[WriteAccess, Depends(require_write_access)],
) -> Any:
    # Only an authenticated operator may publish an audit to the shared slot and
    # the persistent history that every visitor reads. Anonymous uploads are
    # computed and returned inline, then discarded.
    result = upload_decisions(
        csv_text=request.csv,
        audit_name=request.audit_name,
        decision_column=request.decision_column,
        favorable_values=request.favorable_values,
        qualification_column=request.qualification_column,
        qualified_values=request.qualified_values,
        protected_attributes=request.protected_attributes,
        candidate_id_column=request.candidate_id_column,
        minimum_group_size=request.minimum_group_size,
        publish=access.authenticated,
    )
    if "error" in result:
        return JSONResponse(status_code=422, content=result)
    if result.get("published") and result.get("audit_id"):
        record_audit_event(
            action="audit.published",
            actor_type="operator",
            actor_id="operator",
            resource_id=str(result["audit_id"]),
            request_id=http_request.headers.get("x-request-id"),
            inputs={
                "rows": result["rows"],
                "attributes": result["attributes_found"],
            },
            outputs={
                "audit_id": result["audit_id"],
                "grade": result["audit"]["certificate"]["grade"],
                "score": result["audit"]["certificate"]["total"],
            },
            details={
                "audit_name": result["audit_name"],
                "rows": result["rows"],
                "grade": result["audit"]["certificate"]["grade"],
            },
        )
    return result


@app.get("/api/audits", tags=["audit history"])
def audit_history(request: Request, limit: int = 50) -> dict:
    require_private_data_access(request)
    return {
        "audits": list_audits(limit),
        "access": {
            "detail": (
                "Listing shows metadata only. A saved audit's full record "
                "requires the operator key or that audit's access token."
            )
        },
    }


@app.get("/api/audits/drift", tags=["audit history"])
def audit_drift(request: Request, limit: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    """Longitudinal fairness drift summary across persisted aggregate audit runs."""
    require_private_data_access(request)
    return evaluate_audit_drift(limit)


@app.get("/api/audits/{audit_id}", tags=["audit history"])
def audit_detail(audit_id: str, request: Request) -> dict:
    # Per-audit access control: the identifier alone no longer reads the
    # record. Operator key or the audit's own token (issued at upload).
    require_audit_access(request, audit_id)
    result = get_audit(audit_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Audit record not found.")
    return result


@app.delete(
    "/api/audits/{audit_id}",
    tags=["audit history"],
    dependencies=[Depends(require_operator)],
)
def remove_audit(audit_id: str, http_request: Request) -> dict[str, Any]:
    """Operator-only deletion of one persisted aggregate audit record."""
    if not delete_audit(audit_id):
        raise HTTPException(status_code=404, detail="Audit record not found.")
    with UPLOADED_LOCK:
        active = UPLOADED.get("audit")
        if isinstance(active, dict) and active.get("audit_id") == audit_id:
            UPLOADED.update({"df": None, "metadata": None, "audit": None})
    record_audit_event(
        action="audit.deleted",
        actor_type="operator",
        actor_id="operator",
        resource_id=audit_id,
        request_id=http_request.headers.get("x-request-id"),
        inputs={"audit_id": audit_id},
        outputs={"deleted": True},
        details={"audit_id": audit_id},
    )
    return {"deleted": True, "audit_id": audit_id}


@app.post(
    "/api/audits/{audit_id}/token",
    tags=["audit history"],
    dependencies=[Depends(require_operator)],
)
def rotate_audit_token(audit_id: str, http_request: Request) -> dict[str, Any]:
    """Operator-only rotation of an audit's per-record bearer token."""
    token, digest = new_audit_access_token()
    if not update_audit_access_digest(audit_id, digest):
        raise HTTPException(status_code=404, detail="Audit record not found.")
    record_audit_event(
        action="audit.token.rotated",
        actor_type="operator",
        actor_id="operator",
        resource_id=audit_id,
        request_id=http_request.headers.get("x-request-id"),
        inputs={"audit_id": audit_id},
        outputs={"token_digest_prefix": digest[:12]},
        details={"audit_id": audit_id},
    )
    return {
        "ok": True,
        "audit_id": audit_id,
        "audit_access_token": token,
        "note": (
            "Any previous access token for this audit is now invalid. Save this "
            "token now — it is shown only once and only its SHA-256 digest is stored."
        ),
    }


@app.get("/api/audit/export", response_class=JSONResponse, tags=["audit"])
def export_uploaded_audit(request: Request) -> JSONResponse:
    result = uploaded_audit()
    if "error" in result:
        require_private_data_access(request)
        return JSONResponse(status_code=404, content=result)
    _require_uploaded_access(request, result)
    return JSONResponse(
        content=result,
        headers={"Content-Disposition": "attachment; filename=chaoshire-audit.json"},
    )


def _require_uploaded_access(request: Request, result: dict) -> None:
    """Gate the shared ``dataset=uploaded`` slot by its audit's token.

    The slot holds the latest published audit, so the token issued for that
    audit (or the operator key) is required to read it back in any mode.
    Records without an identifier fall back to the private-mode gate.
    """
    audit_id = result.get("audit_id")
    if audit_id:
        require_audit_access(request, str(audit_id))
    else:
        require_private_data_access(request)


def _report_inputs(
    model: ModelQuery, dataset: DatasetQuery, request: Request
) -> tuple[dict, dict | None]:
    """Resolve report inputs; protect uploaded content in private mode."""
    if dataset == "uploaded":
        result = uploaded_audit()
        if "error" in result:
            require_private_data_access(request)
            raise HTTPException(status_code=404, detail=result["error"])
        _require_uploaded_access(request, result)
        return result, None
    return audit(build_decisions(get_model(model))), run_chaos_suite(model, evidence_limit=0)


@app.post("/api/agent/review", tags=["fairness agent"])
def agent_review(request: AgentReviewRequest, http_request: Request) -> dict:
    result, chaos_result = _report_inputs(request.model, request.dataset, http_request)
    review = review_audit(result, chaos_result if request.include_chaos else None)
    record_audit_event(
        action="agent.reviewed",
        actor_type="agent",
        actor_id=str(review["agent"]["mode"]),
        resource_id=str(review["review_id"]),
        request_id=http_request.headers.get("x-request-id"),
        inputs={
            "model": request.model,
            "dataset": request.dataset,
            "include_chaos": request.include_chaos,
        },
        outputs={"review_id": review["review_id"], "disposition": review["disposition"]},
        details={
            "model": request.model,
            "dataset": request.dataset,
            "disposition": review["disposition"],
            "finding_count": review["risk_summary"]["total"],
        },
    )
    return review


@app.post("/api/agent/investigate", tags=["fairness agent"])
def agent_investigate(request: InvestigateRequest, http_request: Request) -> dict[str, Any]:
    """Run an audited, citation-verified multi-step fairness investigation."""
    return investigate_model(
        model=request.model,
        question=request.question,
        include_mitigation=request.include_mitigation,
        request_id=http_request.headers.get("x-request-id"),
    )


@app.get("/api/evidence", tags=["evidence"])
def evidence_bundle(model: ModelQuery, dataset: DatasetQuery, request: Request) -> dict:
    result, chaos_result = _report_inputs(model, dataset, request)
    review = review_audit(result, chaos_result)
    return build_evidence_bundle(result, chaos_result, review)


@app.post("/api/evidence/verify", tags=["evidence"])
def verify_evidence(request: EvidenceVerifyRequest) -> dict:
    return verify_evidence_bundle(request.bundle)


@app.get("/api/report.html", response_class=HTMLResponse, tags=["reports"])
def html_report(model: ModelQuery, dataset: DatasetQuery, request: Request) -> HTMLResponse:
    result, chaos_result = _report_inputs(model, dataset, request)
    return HTMLResponse(
        render_html_report(result, chaos_result),
        headers={"Content-Disposition": "attachment; filename=chaoshire-report.html"},
    )


@app.get("/api/report.pdf", tags=["reports"])
def pdf_report(model: ModelQuery, dataset: DatasetQuery, request: Request) -> Response:
    result, chaos_result = _report_inputs(model, dataset, request)
    return Response(
        render_pdf_report(result, chaos_result),
        media_type="application/pdf",
        headers={"Content-Disposition": "attachment; filename=chaoshire-report.pdf"},
    )


@app.get("/api/sample.csv", response_class=PlainTextResponse, tags=["audit"])
def get_sample_csv() -> str:
    return sample_csv()
