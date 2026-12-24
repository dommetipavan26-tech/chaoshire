# Security and data safety

ChaosHire's public deployment is a demonstration environment. **Do not upload real applicant or employee data.** Use synthetic or properly anonymized records only.

This document describes the posture the shipped configuration actually enforces, not an aspiration. Every claim below is covered by a test in `tests/`; the test name is given where it helps.

## Write access

| Control | Default | Env var |
|---|---|---|
| Operator key for publishing writes | *unset locally, generated at deploy time* | `CHAOSHIRE_API_KEY` |
| Private single-operator data mode | `0` (public synthetic demo) | `CHAOSHIRE_PRIVATE_MODE` |
| Anonymous writes accepted at all | `1` (allowed, but never published; forced off in private mode) | `CHAOSHIRE_ALLOW_ANONYMOUS_WRITES` |
| Read rate limit | `120`/minute/IP | `CHAOSHIRE_RATE_LIMIT_PER_MINUTE` |
| Write rate limit | `6`/minute/IP | `CHAOSHIRE_WRITE_RATE_LIMIT_PER_MINUTE` |
| Request body cap | `5,500,000` bytes | `CHAOSHIRE_MAX_BODY_BYTES` |
| Appeal queue capacity | `200` entries, FIFO; anonymous evicted first | `CHAOSHIRE_MAX_APPEALS` |
| Anonymous appeal budget | `2`/minute/IP, on top of the write budget | `CHAOSHIRE_ANONYMOUS_APPEALS_PER_MINUTE` |
| Trust `X-Forwarded-For` for rate-limit buckets | `0` (`1` on Render, behind its proxy) | `CHAOSHIRE_TRUST_FORWARDED_FOR` |
| Disclose budgets on `/api/meta` | follows anonymous-writes; set `0` in production | `CHAOSHIRE_DISCLOSE_WRITE_POSTURE` |
| Audit history declared durable | `0` (honest for Render free) | `CHAOSHIRE_AUDIT_HISTORY_DURABLE` |

`render.yaml` sets `CHAOSHIRE_API_KEY` with `generateValue: true`, so a public
deploy gets a real secret rather than an unset one, and sets every rate limit to
a non-zero value.

**Holding the key is what makes an upload *published*.** An authenticated upload
is written to the persistent audit history, receives an `AUD-*` identifier, and
becomes the shared `dataset=uploaded` artifact. An anonymous upload is audited,
returned to the caller, and discarded: `published: false`, `audit_id: null`, and
it never appears in `/api/audits` or the shared slot. That is what closes the
defacement path — previously any visitor could write an attacker-chosen audit
name into the history every other visitor reads — without removing the
interactive demo. Audit names are additionally normalised by
`sanitise_audit_name()`: control characters become spaces, whitespace runs
collapse, and the result is capped at 60 characters.

The gateway fails closed. With anonymous writes disabled and no key configured
it answers `503` rather than silently accepting writes, which is what the old
no-op configuration did.

Set `CHAOSHIRE_PRIVATE_MODE=1` for an opt-in **single-operator** boundary. It
forces the write-gated upload, appeal and connector routes to require the
configured key, and requires that key to read published history, the appeal
listing, or any uploaded-dataset audit/report/evidence/export. A missing key
fails closed (`503`); a missing or incorrect key on configured deployments
returns `401`. Public posture details are hidden on `/api/meta` even if
`CHAOSHIRE_DISCLOSE_WRITE_POSTURE=1`. Synthetic reference-model endpoints remain
public. The browser never receives the key, so private operations use an
authenticated API client. This mode is **not** user accounts, per-audit ACLs,
or tenant isolation; everyone holding the shared key has the same workspace.

`GET /api/meta` returns the resolved posture as `platform` **when disclosure is
on** (the public demo). Private deployments set
`CHAOSHIRE_DISCLOSE_WRITE_POSTURE=0` and the same facts move to authenticated
`GET /api/ops/posture`. `GET /api/ops/whoami` returns the rate-limit bucket key
for the current request so the left-most-XFF rule and the instance-wide
`write:_instance` backstop can be proved against the live proxy, not just read
as a config flag. `scripts/probe_xff.py` automates that probe.
`tests/api/test_write_access.py` covers all of the above.

## Content security

- Responses carry a per-request **nonce-based Content-Security-Policy**:
  `default-src 'self'; style-src 'self'; script-src 'self' 'nonce-…';
  img-src 'self' data:; connect-src 'self'; frame-ancestors 'none';
  base-uri 'self'; form-action 'self'`. There is no `unsafe-inline` in script- or
  style-src. The nonce is regenerated per request so a leaked page cannot be replayed.
- `chaoshire/web/index.html` contains exactly one `<script>` tag, carries no inline event
  handlers, and builds no HTML by unescaped string concatenation. Its `esc()`
  helper escapes `& < > " '` and the backtick. Every interpolation into an
  attribute that can break out (`href`, `src`, `value`, `title`, `alt`,
  `placeholder`, `id`, `for`, `name`, `data-*`) goes through `esc()` or
  `encodeURIComponent()`; the remaining `class`/`style`/`aria-*` interpolations
  are a frozen, reviewed presentational allowlist.
  `tests/web/test_html_escaping.py` asserts the invariant mechanically and includes a
  regression test that uploads a hostile group value containing
  `" onerror="…` and confirms it renders as inert text.
- Server-rendered HTML and PDF reports escape through `html.escape(quote=True)`
  and a PDF string escaper that neutralises `\`, `(` and `)`.
- `pip-audit` runs in `.github/workflows/security.yml` against all three constraint
  files (`py311`, `py312`, `py313`). Currently `CVE-2026-137940` (`pillow==13.0.0`)
  carries a narrow, documented `--ignore-vuln` waiver because no upstream fix is
  published yet and Pillow is strictly an offline maintenance dependency
  (`requirements-maintenance.txt`, never installed in the runtime image or app).
  Remove that waiver as soon as a patched Pillow release is available.
- **Exception text never reaches a response body — and credential-bearing connector exceptions never reach logs either.** Remote-connector failures
  return `502` with the failure category and the exception *class* as `reason`,
  and server logs record only the model identifier and exception class (never the
  raw upstream exception text, which can embed URLs, proxy settings, or
  credential fragments). CSV parse failures return `422` with
  `(ParserError)`-style class names while logging the parser detail server-side.
  `tests/infrastructure/test_security_connectors.py` asserts that a connector
  exception carrying `https://operator:sk-live-SUPERSECRET@…?token=abc123` leaks
  none of those fragments into either the HTTP response body or the server log.
- Styles live in a same-origin, content-versioned stylesheet; dynamic values use
  DOM CSSOM properties rather than static inline `style` attributes. The CSP
  forbids `style-src 'unsafe-inline'`.
- The operator API key and optional connector/webhook credentials remain in
  server environment variables. They are never rendered into the frontend;
  a regression test seeds a canary key and checks the public assets and meta API.
- On Render, HTTPS is required (or explicitly enabled with
  `CHAOSHIRE_FORCE_HTTPS=1`) and a secure response carries HSTS. The redirect
  goes to a configured canonical HTTPS origin, never an untrusted Host header.
  Trust `X-Forwarded-Proto` only behind a proxy that overwrites the header;
  the public Render service is hand-managed, so verify its environment and
  redirects independently of `render.yaml` before claiming a live rollout.

## Fairness-specific controls

- **Per-group threshold calibration is not offered as a mitigation.** Setting
  different cutoff scores by race, colour, religion, sex or national origin in an
  employment test is an unlawful employment practice under
  [42 U.S.C. § 2000e-2(l)](https://www.law.cornell.edu/uscode/text/42/2000e-2)
  (Civil Rights Act of 1991). `mitigate(["calibrate"])` is rejected at the schema
  level with HTTP 422. The computation still exists as a labelled research
  contrast, reachable only with `threshold_contrast_acknowledged: true`, reported
  under its own `research_contrast` key, never merged into a mitigation result,
  and accompanied by the statute, its text and a "not legal advice" notice in
  every response that mentions it. `tests/core/test_threshold_contrast.py`.
- **The fairness risk score is measured, not padded.**
  `total = measured / available × 100`. Earlier versions added an unconditional
  15 "transparency" points that were never measured and capped a perfect result
  at 85. The denominator switches between 85 (ground-truth qualification labels
  present) and 60 (not), and that switch is disclosed through `basis`,
  `available_points`, `unmeasured_components` and `comparable_with_full_basis`
  rather than hidden behind two identical-looking numbers.
  `tests/core/test_certificate_scale.py`.

## Static analysis

CodeQL runs on every push and pull request (`.github/workflows/security.yml`,
plus the repository's code-scanning results check). One accepted deviation is
recorded here because it is a deliberate design decision rather than an oversight:

- `py/clear-text-storage-sensitive-data` (CWE-312) and its sibling
  `py/clear-text-logging-sensitive-data` fire on `chaoshire train
  --include-protected`, which reports a contrast fit trained *with* protected
  attributes. **The alert is dismissed as a false positive in the code-scanning
  UI**; the reasoning is recorded here so the dismissal can be re-audited.

  CodeQL classifies these values as "sensitive data (private)" by *name
  heuristics* — `semmle/python/dataflow/new/SensitiveDataSources.qll` matches
  identifiers, string literals, attribute names and parameter names that look
  like credentials or personal data. This project's vocabulary is protected
  attributes (`PROTECTED_FEATURES`, `gender_M`, `eth_G2`, `age_50+`,
  `include_protected`), so every value downstream of the contrast fit inherits
  the taint — including the certificate total and the gender disparate impact,
  which are computed from it by arithmetic. Two consequences follow. First, the
  verdict cannot be avoided by reducing what is emitted: trimming the raw
  coefficients left the certificate and the impact ratio flagged. Second, it
  cannot be avoided by changing the sink: moving the report from `print` to a
  file simply swapped the logging query for the storage query, because both
  share the same source model.

  It is a false positive on the merits. The fixture is the bundled synthetic
  1,000-row population, no real candidate data exists in this repository or in
  any deployment of it, and the same protected-attribute weights are already
  published as constants in `chaoshire/models.py`. The CWE-312 threat model —
  clear-text exposure of credentials or personal data on storage a third party
  can read — does not describe a report the operator asked for, in their own
  working directory, under `reports/generated/`, which `.gitignore` excludes.

  Inline `# codeql[...]` suppression comments are not honoured by this
  repository's code-scanning configuration (verified across four revisions of
  the sink: the `json.dumps` argument, the enclosing `print`, a single-line
  `sys.stdout.write`, and the `write_text` call). Excluding the two queries via
  `.github/codeql-config.yml` was considered and rejected: it would stop them
  catching a genuine "password written to a log" or "secret persisted to disk"
  bug anywhere else in the package. Dismissing this one alert is the narrower
  action, and it is the disposition GitHub's own guidance recommends for a
  genuine false positive.

  The CLI still writes the whole report to
  `reports/generated/protected-contrast.json` (`--out` overrides the path) and
  prints only a static acknowledgement, which is the better channel for a
  machine-readable report regardless of the scanner; `tests/core/test_trained_model.py`
  enforces both halves. **Re-review this dismissal — and never rely on it — before
  any deployment that handles real candidate data.**

## Automated supply-chain checks

`.github/workflows/security.yml` runs the runtime/development dependency audit
(`pip-audit`) and CodeQL. It now also configures actionlint, a Gitleaks scan with
`fetch-depth: 0` for complete Git history, and Trivy against the built runtime
image (OS and library findings; fixed HIGH/CRITICAL findings fail the job,
unfixed findings are reported but do not block). These checks passed on pull
request #57; the Trivy result is under its ignore-unfixed policy, so review the
full output for any findings requiring follow-up. The tagged release workflow
is configured to attach an SPDX SBOM and GitHub artifact attestations for
release provenance and the SBOM; those attestations have not run and must be
verified after a release. None of these automated gates replaces secret
rotation, independent review, or an operational response to a finding.

## Current limitations

- Raw uploaded CSV rows and appeals are stored in process memory; both are bounded (request-size cap and a 200-entry appeal queue) but neither survives a restart. `GET /api/appeals` serves **redacted copies** only — names masked to initials; emails, bare 7+ digit runs and phone-like runs replaced with `[email redacted]`, `[number redacted]` and `[phone redacted]` — and discloses the rules in the response (`chaoshire/redaction.py`). Redaction is mechanical string matching and can miss novel identifier formats; the "synthetic data only" rule for the public demo still applies.
- Named aggregate audit results and interpretation settings are stored in SQLite; raw candidate rows and IDs are not written to history.
- Render free-tier storage is ephemeral and must not be treated as a durable record system.
- There are no user accounts, roles, or tenants. Write access is a single shared operator key; anyone holding it can publish. Published audit *records* additionally carry a per-audit access token (issued once at upload, stored only as a SHA-256 digest): reading `GET /api/audits/{audit_id}` or the shared uploaded slot requires the operator key or that audit's token (`X-Audit-Access-Token` header or `access_token` query parameter), and unauthenticated probing cannot distinguish unknown from unauthorised identifiers. A token is a bearer capability for one aggregate audit, not an account or ownership system. Optional `CHAOSHIRE_PRIVATE_MODE=1` applies the operator key to shared-data reads, but does not create separate workspaces.
- In the default public demo mode, aggregate history remains readable to visitors. Private mode gates those history endpoints and appeal listings.
- The process has a single shared upload slot for *published* uploads: `/api/audit?dataset=uploaded`, `/api/audit/export`, `/api/evidence?dataset=uploaded`, and uploaded report/review endpoints refer to the most recent authenticated upload. Private mode protects those reads with the operator key but does not make the slot per-user or per-audit. Only aggregate metrics and interpretation settings are exposed, and the slot is swapped under a lock so concurrent uploads cannot interleave.
- Rate limits are per resolved client IP and **process-local memory**: they reset on restart and they double if the process is replicated. Behind a proxy without `CHAOSHIRE_TRUST_FORWARDED_FOR=1` every visitor shares one bucket; with it enabled only the left-most `X-Forwarded-For` entry (the client IP Render observed, with any `:port` stripped) is used, and a process-wide `write:_instance` bucket at the same write budget enforces the advertised cap even when per-client keys diverge. A client still cannot rotate the header to evade the limit, and the backstop proves it even when identity fails — verify with `GET /api/ops/whoami` or `scripts/probe_xff.py`.
- `/api/meta` is a recon surface when disclosure is on. Turn it off
  (`CHAOSHIRE_DISCLOSE_WRITE_POSTURE=0`) before hosting real data.
- Anonymous `POST /api/appeals` is still public-write on the demo, but
  anonymous entries are evicted before authenticated ones and have a tighter
  per-client budget.
- Responses include request IDs, security headers, a nonce-based content policy, request-size enforcement, and rate limiting; these controls have not undergone an independent security assessment.
- The application has not undergone an independent security or privacy assessment.
- The demonstration is not designed for sensitive production workloads.

## Reporting a vulnerability

Report security or privacy issues privately through GitHub's private vulnerability reporting: open the repository's **Security** tab and choose **Report a vulnerability**, or go directly to <https://github.com/dommetipavan26-tech/chaoshire/security/advisories/new>. Only you and the repository's maintainers can see the report; a free GitHub account is required. Please do not open a public issue containing exploitation details or personal information. Include the affected component, reproduction steps, likely impact, and a suggested fix if available.

The website's Privacy Policy and Terms link to this form as their private contact route, so private vulnerability reporting must stay enabled (**Settings → Advanced Security → Private vulnerability reporting**).

Production adoption would require authentication, authorization, encryption, secure storage, retention controls, audit logging, dependency scanning, privacy review, and legal review.


## Bounded integration safeguards — 1 October 2026

- Read/write budget semantics remain unchanged; the limiter admits at most 4,096 identities, lazily expires inactive windows, and fails closed at capacity rather than resetting live budgets through eviction. Operator-only `GET /api/ops/metrics` exposes counts and bounds, never IP keys.
- Optional webhook delivery uses four daemon workers and at most 256 **pending plus in-flight** events; each serialized event is capped at 64 KiB. Backpressure drops events without blocking request handlers. HMAC secrets are captured at enqueue time; exceptions are logged by class, not credential-bearing text. This is best-effort delivery, not a durable queue.
- Remote adapters require HTTPS unless an operator explicitly sets `allow_http: true`; URLs with userinfo, queries or fragments are refused. Timeouts are finite in (0, 120] seconds. Redirects are not followed with bearer credentials; identity-encoded response bytes are capped before JSON parsing. Malformed accepted/qualified labels, scores, or required groups cannot generate a certificate and return a sanitized 502.
- The benchmark downloader fails closed on digest mismatch, bounds size, and atomically installs verified files. Experimental opt-in does not turn mismatched input into verified evidence.
- All external GitHub Actions are pinned to verified commit IDs. Linux CPython 3.11/3.12 version constraints include build and optional-tool dependencies; they are version pins, not distribution hashes or cross-platform guarantees. Separate audits of both complete constraint files report no known advisories at this checkpoint.

These changes do not create user accounts, tenant isolation, a durable public deployment, legal certification, independent security review, or browser/OS/container vulnerability guarantees.
