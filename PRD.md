# Product Requirements Document — Enterprise Agentic AI Platform Suite

| | |
|---|---|
| **Version** | 2.0 (final) |
| **Date** | 2026-07-23 |
| **Supersedes** | v1.0 — archived at [`docs/prd_v1_original.md`](docs/prd_v1_original.md); changelog in [Appendix A](#appendix-a--changelog-from-v10) |
| **Audience** | Enterprise engineering leads, GSI practice partners, CXOs |
| **Core runtime** | MCP Python SDK (FastMCP), Anthropic Claude Agent SDK, Python 3.12 + uv |

> **Disclaimer.** This is an independent portfolio project. It is not affiliated with, endorsed by, or connected to Workday, Inc. All data in this repository is synthetic; entity names mirror common HCM/Financials domain concepts for realism only. No Workday trademarks, logos, or proprietary APIs are used.

---

## 1. Executive Overview

Enterprises adopting agentic AI against systems of record (HCM, Financials) consistently hit the same three walls:

1. **Governance** — an LLM agent is a new kind of client: it must be authenticated, authorized *per call*, given only the fields its principal is entitled to see, and audited — without breaking the tool-calling contract it depends on.
2. **Orchestration** — real business workflows (headcount approval, budget commitment) span multiple specialist domains and require a human decision before anything is committed.
3. **Economics** — nobody signs an enterprise AI contract without a defensible answer to "what does this cost at 10,000 seats, and where do we hit rate limits?"

This suite implements all three walls end-to-end, on a synthetic Workday-shaped HCM/Financials data platform:

- **Module 1 — Governed MCP Server**: a Model Context Protocol server enforcing zero-trust access (JWT → role → scope → row → field) with per-role field redaction and structured audit telemetry at the tool layer.
- **Module 2 — A2A Workflow Orchestrator**: a deterministic orchestration engine coordinating specialist Claude agents (HR, Finance) over a typed agent-to-agent message protocol, with a persisted human-in-the-loop approval gate and a CXO value dashboard.
- **Module 3 — Token & Cost Forecast Engine**: a CLI that parses real execution telemetry from Modules 1–2 and produces seat-scaled consumption forecasts, cache-efficiency scenarios, rate-limit/concurrency analysis, and an executive GSI Partner Blueprint.

The three modules share one telemetry contract: Module 1 proves *governance*, Module 2 proves *orchestration*, Module 3 proves *economics* — from the same recorded runs.

## 2. Success Criteria & Non-Goals

### Success criteria

| # | Criterion | Verified by |
|---|---|---|
| S1 | A reviewer reaches a working demo in ≤ 5 commands from a fresh clone | README quickstart, fresh-clone test |
| S2 | CI is green with **zero secrets configured** | `.github/workflows/ci.yml` |
| S3 | Security tests prove denial paths (wrong scope, row escalation, PII leakage) — not just happy paths | `tests/test_security_guardrails.py` |
| S4 | Every dashboard/forecast figure is tagged `[measured]` or `[assumption]` — nothing looks fabricated | dashboard + blueprint output |
| S5 | Forecasts derive from **real recorded agent runs**, not invented numbers | committed `data/sample_runs/` |
| S6 | Repo passes lint (ruff), type check (pyright), and full pytest suite | `make ci` |

### Non-goals

- **No real Workday integration** — no Workday APIs, tenants, or SDKs; the MCP server simulates an HCM/Financials platform with synthetic data.
- **No real PII** — all workers are generated; SSNs use the SSA-invalid `000-XX-XXXX` range.
- **No production deployment infra** — local-first by design (no Docker/K8s/cloud manifests).
- **No full A2A-spec compliance** — the message protocol is *modeled on* the open A2A protocol's concepts (task lifecycle, parts, artifacts) and says so; agent cards and JSON-RPC transport are out of scope.
- **No UI** — CLI + generated Markdown artifacts only.

## 3. Module 0 — Shared Foundations

Everything below is built first and frozen before module work begins.

### 3.1 Synthetic Workday-shaped data model (`src/core/data/`)

| Entity | Key fields | Notes |
|---|---|---|
| `Worker` | worker_id (EMP-####), legal_name, preferred_name, email, hire_date, ssn, home_address, cost_center_id, position_id, manager_id | ssn always from invalid `000-XX-XXXX` range |
| `Position` | position_id (POS-####), job_profile, management_level (IC1–IC6, M3–M6, E7+), cost_center_id, worker_id (null = open), fiscal_year_opened | open positions drive headcount scenarios |
| `CompensationGrade` | grade_id, job_profile_family, management_level, band_min/mid/max (USD) | band checks for offers |
| `WorkerCompensation` | worker_id, grade_id, base_salary, bonus_target_pct, equity_annual | joined to Worker |
| `CostCenter` | cost_center_id (CC-####), name, department, region | |
| `SupervisoryOrg` | org_id, name, manager_worker_id, member_worker_ids, parent_org_id | relationship resolution (self/report/other) |
| `ExpensePolicy` | policy_id, category, per_item_limit, per_report_limit, receipt_required_above | drives POLICY_VIOLATION demos |
| `DepartmentBudget` | cost_center_id, fiscal_quarter (FY26-Q3), budget, actuals, committed, headcount_budget, headcount_actual | drives variance + affordability |

- ~60 workers across ~8 supervisory orgs and ~6 cost centers; generated by a **seeded deterministic generator** (`random.Random(4242)`) — regeneration is byte-identical.
- Fixtures are committed JSON under `src/core/data/fixtures/`; `DataStore` provides typed lookups and management-chain / org-membership queries.

### 3.2 Identity: roles, scopes, JWTs (`src/core/identity.py`, `src/core/tokens/`)

Roles × scopes matrix (a token's claimed scopes are always intersected with its role's row — a token can never exceed its role):

| Scope | employee | manager | hr_partner | finance_analyst | cxo |
|---|:-:|:-:|:-:|:-:|:-:|
| `comp.read.self` | ✓ | ✓ | ✓ | ✓ | ✓ |
| `comp.read.team` | | ✓ | | | |
| `comp.read.all` | | | ✓ | | |
| `comp.read.aggregate` (bands/grades only) | | | ✓ | ✓ | ✓ |
| `comp.pii.read` (address; tokenized SSN) | | | ✓ | | |
| `expense.submit.self` | ✓ | ✓ | ✓ | ✓ | ✓ |
| `variance.read.all` | | | | ✓ | ✓ |
| `headcount.commit` | | | | | ✓ |

- **JWT claims**: `iss="agentic-suite-dev"`, `aud="hcm-mcp"`, `sub` (worker_id), `role`, `scopes[]`, `jti`, `iat`, `exp`. HS256; dev secret from `.env` (`JWT_SECRET`); 30s clock leeway.
- **Dev issuer CLI**: `suite mint-token --role hr_partner --sub EMP-1002 --ttl 3600` prints the JWT plus decoded claims. Demo-only; documented as such.

### 3.3 Field redaction policy (`src/core/policy/`)

Data-driven rules per (resource, role, relationship) with actions `allow | mask_last4 | band_only | tokenize | remove`. Relationship (`self` / `report` / `other`) resolves through the supervisory-org chain. Canonical behavior for `compensation_profile`:

| Viewer → target | salary | equity/bonus | band | ssn | home_address |
|---|---|---|---|---|---|
| any → self | allow | allow | allow | mask_last4 | allow |
| manager → direct report | allow | allow | allow | remove | remove |
| manager → other | band_only | remove | allow | remove | remove |
| hr_partner → any | allow | allow | allow | tokenize (+ last4) | allow |
| finance_analyst / cxo → any | band_only | remove | allow | remove | remove |
| employee → other | **row-level AUTHZ_DENIED** (before field redaction) | | | | |

SSN tokenization is deterministic HMAC-SHA256 (`tok_ssn_<16 hex>`) — joinable across calls, non-reversible. Redacted field paths are recorded in every audit event.

### 3.4 Unified telemetry contract (`src/telemetry/events.py`)

Two JSONL event kinds, `schema_version: "1.0"`, joined on `trace_id` (32-hex; propagated M2 → M1 via `X-Trace-Id` header). Per-process files (`telemetry-server.jsonl`, `telemetry-agents.jsonl`) prevent interleaved writes; the parser merges.

**`tool_span`** — emitted by Module 1 for *every* invocation, including denials:
`trace_id, span_id, parent_span_id, ts, caller_sub, caller_role, tool_name, authz_decision (allow|deny_scope|deny_policy|unauthenticated|error), error_code, redacted_fields[], latency_ms, request_bytes, response_bytes, transport, session_id`

**`agent_turn`** — emitted by Module 2 once per delegated agent task:
`trace_id, span_id, parent_span_id, ts, run_id, workflow, agent_name, model, task_index, num_model_turns, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, cost_usd, latency_ms, num_tool_calls, stop_reason`

> Design note (corrects v1): the MCP server cannot observe LLM token usage — only the agent runtime can. Server-side events therefore carry `request_bytes`/`response_bytes`; token and cost fields live exclusively on `agent_turn` events. Module 3 joins the two kinds by `trace_id`.

### 3.5 Configuration (`config/`)

- `model_pricing.json` — per-model $/MTok (input, output, cache_write, cache_read) with mandatory `as_of` + `source`; loaders reject tables without `as_of`.
- `rate_limit_tiers.json` — API tier table (rpm, itpm, otpm per tier) with `as_of` + `source`.
- `benchmarks.json` — manual-process baselines (e.g. headcount approval ≈ 4.5 hrs), explicitly labeled **illustrative and editable**; only ever rendered with an `[assumption]` tag.

## 4. Module 1 — Governed MCP Server

### 4.1 Goal

A custom MCP server simulating an enterprise HCM/Financials platform, where zero-trust enforcement happens **at the MCP layer**: authenticate the caller, authorize per tool call, redact per role, audit everything — while returning errors the calling LLM can actually reason about.

### 4.2 Tools (all governed)

| Tool | Required scope(s) | Behavior |
|---|---|---|
| `get_employee_compensation(employee_id)` | `comp.read.self` \| `.team` \| `.all` (row-resolved) | Salary, equity, bonus, band; per-role redaction |
| `get_compensation_grade(job_profile, management_level)` | `comp.read.aggregate` | Band min/mid/max for a profile+level (new-position offers) |
| `submit_expense_report(employee_id, line_items, total_amount)` | `expense.submit.self` | Validates against `ExpensePolicy`; violations name the rule id |
| `query_financial_variance(department_id, fiscal_quarter)` | `variance.read.all` | Budget vs actuals vs committed, variance %, headcount budget |
| `commit_headcount_request(request)` | `headcount.commit` (cxo only) | **The HITL-gated write.** Appends to a run-local ledger (never mutates fixtures); idempotent on `position_request_id` |

### 4.3 Governance pipeline

Every tool runs through `@governed_tool` middleware, in this order:

```
JWT verify (transport) → Principal → [1] scope gate → [2] input validation
  → [3] row-level policy + business rules → [4] execute (pure domain handler)
  → [5] per-role field redaction → [6] audit emit (finally — denials always audited)
```

### 4.4 Error model (corrects v1)

- **Transport 401** only for authentication failures (missing/invalid/expired JWT), with `WWW-Authenticate: Bearer` and a minimal body.
- **Everything else is in-band**: every tool returns `ToolResponse{ok, data?, error?}` where `error = {code: AUTHZ_DENIED | POLICY_VIOLATION | NOT_FOUND | VALIDATION_ERROR | INTERNAL_ERROR, message (safe, static), remediation?, correlation_id}`. The JSON-RPC result is always "successful"; the envelope is the contract. No stack traces, paths, or fixture internals ever appear in error bodies (regex-asserted in tests).

### 4.5 Transport

- **Primary: streamable HTTP** — JWT rides `Authorization: Bearer` per request through a purpose-built ASGI auth middleware (the auth code is the showcase; visible and self-contained). Enables three concurrent agents with three different identities against one server — the core zero-trust demo. `stateless_http=True`; `/healthz` endpoint.
- **Secondary: stdio** — for MCP Inspector/desktop clients; process reads `MCP_DEV_TOKEN` at startup and pins one principal per process (documented as the weaker mode).

### 4.6 Acceptance criteria

- No token → HTTP 401 + `WWW-Authenticate`; garbage/expired/tampered/wrong-audience tokens rejected.
- Full redaction table (§3.3) holds end-to-end through a real MCP client session per role.
- `finance_analyst` responses **do not contain** `ssn`/`home_address` keys at all.
- Over-limit expense → `POLICY_VIOLATION` naming the violated rule id.
- Every invocation (including every denial) appends exactly one schema-valid `tool_span`.
- Attack-matrix tests: wrong scope → `AUTHZ_DENIED`; employee→other row escalation denied; error bodies leak nothing.

## 5. Module 2 — A2A Workflow Orchestrator

### 5.1 Goal & scenario

Process **"Automated Headcount & Budget Approval"** end-to-end: *"I need to hire a Staff Engineer in Q3 for $190k"* → decompose → HR validation → Finance validation → human approval → governed commit → value dashboard.

### 5.2 Topology (corrects/specifies v1)

- **Deterministic Python engine** (`engine.py`) owns control flow: task state machine, A2A envelope routing, state persistence, telemetry emission. *LLMs reason; they never own control flow.*
- **Three specialist Claude agents** via Claude Agent SDK, each a separate `ClaudeSDKClient` with its own role-scoped JWT to the shared Module 1 server:
  - **Orchestrator agent** — decomposes the NL goal into a typed `HeadcountRequest`.
  - **HR specialist** (`hr_partner` token) — validates job level exists and $190k vs compensation band via MCP tools.
  - **Finance specialist** (`finance_analyst` token) — checks Q3 budget variance and affordability via MCP tools.
  - The commit step runs under a `cxo` token — the only role holding `headcount.commit`.
- Because each agent presents a different identity, the audit log **proves the same server redacts differently per caller** — the zero-trust story, demonstrated rather than claimed.
- Execution is **live-only** (real Claude API calls). Real run outputs are committed under `data/sample_runs/` so reviewers see full results without an API key; CI exercises all deterministic logic via fake agent adapters.

### 5.3 A2A message protocol (`src/orchestrator/protocols/a2a_schema.py`)

Pydantic v2 envelope **modeled on the open A2A protocol's concepts** (task lifecycle, parts, artifacts) — documented as A2A-inspired, not spec-compliant:

- `TaskState`: `submitted → working → input_required → completed | failed`
- `Part = TextPart | DataPart` (discriminated); typed `DataPart` payloads: `HeadcountRequest`, `HRFindings`, `FinanceFindings`, `ApprovalDecision`, `CommitReceipt`
- `A2AMessage`, `Artifact`, `Task` (with history), `A2AEnvelope{sender, recipient, kind: task_request|task_status|task_result}`

### 5.4 Human-in-the-loop gate — three independent controls

1. **Engine gate** — after Finance findings, the task enters `input_required`; state is atomically persisted (`runs/<run_id>/state.json`, tmp+rename); a Rich approval panel prints; the process exits. `suite approve <run_id>` / `suite deny <run_id> --reason "..."` records an `ApprovalDecision` and resumes (approve → commit; deny → `failed` with rationale). Approve is idempotent; resume is crash-safe.
2. **SDK gate** — the commit client's `can_use_tool` callback blocks any `mcp__hcm__commit_*` tool unless a valid approved `ApprovalDecision` exists on disk for this run — even a prompt-injected agent cannot commit without the human artifact.
3. **Server gate** — `commit_headcount_request` requires the `headcount.commit` scope; non-cxo tokens are denied server-side regardless.

### 5.5 CXO value dashboard (`src/reports/value_dashboard.py`)

Parses the run's telemetry and renders (Rich console + `runs/<run_id>/dashboard.md`):
- Automated cycle time (agent + tool spans; human-gate wait excluded and shown separately) — `[measured]`
- Total token cost, tokens by agent, cache utilization — `[measured]`
- Governance evidence: denials encountered, fields redacted per caller — `[measured]`
- Manual-process comparison (from `config/benchmarks.json`) — `[assumption]`, labeled illustrative

### 5.6 Acceptance criteria

- Live `suite demo "<goal>"` reaches `input_required`, persists state, exits; `approve` resumes to `completed` with exactly one idempotent ledger commit carrying the `ApprovalDecision`; `deny` ends `failed` with rationale.
- `can_use_tool` blocks commit without an approval file (unit-tested with fakes).
- Every delegated task emits one schema-valid `agent_turn`; the run's `tool_span`s and `agent_turn`s share one `trace_id`.
- Engine state machine fully covered by fake-adapter tests (no API calls in CI).

## 6. Module 3 — Token & Cost Forecast Engine

### 6.1 Goal

Turn recorded telemetry into the artifact a partner architect actually presents: a defensible consumption forecast and capacity plan.

### 6.2 Measured inputs (from parsed runs)

Per workflow *w* over N runs: mean prompt tokens/run `P_w` (input + cache_read + cache_write), mean output tokens/run `O_w`, mean API requests/run `q_w`, measured cache-hit fraction `h_meas`, cache-write fraction `w_frac`, mean automated duration `D_w`. Every quantity's provenance is recorded (`measured | default | flag`) in an `AssumptionRegistry`.

### 6.3 Forecast math (explicit — corrects v1's unspecified model)

Per-run cost under cache scenario `h ∈ {0, h_meas, h_opt=0.85}`:

```
w(h)   = 0 if h == 0 else min(w_frac, 1 − h)
U(h)   = (1 − h − w(h)) · P_w                    # billed uncached input
c_w(h) = [U(h)·p_in + h·P_w·p_read + w(h)·P_w·p_write + O_w·p_out] / 1e6
```

Volume & spend (seats S, runs/user/month R_w, YoY growth g, months m = 1..M):

```
N_w(m) = S · R_w · (1+g)^((m−1)/12)
cost(m,h) = Σ_w N_w(m) · c_w(h);  year1(h) = Σ_{m≤12} cost(m,h)
cache_savings(m) = cost(m,0) − cost(m,h_meas);  cost_per_process = c_w(h_meas)
```

`--mode production` capacity analysis (vs `config/rate_limit_tiers.json`):

```
λ_peak = [Σ_w N_w(m*) / (21 workdays · 8 peak hrs · 60 min)] · k   (burst k=3)
RPM_req = λ_peak·q̄;  ITPM_req = λ_peak·P̄;  OTPM_req = λ_peak·Ō
tier* = lowest tier satisfying all three; bottleneck = argmax(required/limit)
L_concurrent = λ_peak · D̄  (Little's law);  pool = ceil(1.5 · L_concurrent)
```

### 6.4 CLI & outputs

`suite forecast --runs data/sample_runs --seats 100 --seats 10000 --growth 0.30 --horizon 36 --cache-scenarios zero,measured,optimized --mode sandbox|production --out <dir>`

Outputs: **GSI Partner Blueprint** (`blueprint.md` via `templates/partner_blueprint.md.j2`, rendered with `StrictUndefined`) + machine-readable `forecast.json` — both embedding the exact pricing snapshot used and an auto-generated **assumptions appendix** listing every non-measured input with provenance.

### 6.5 Acceptance criteria

- Golden tests match hand-computed values for all cache scenarios, tier selection, bottleneck dimension, and concurrency.
- Every default-sourced input appears in the rendered assumptions section.
- `--mode` toggles the capacity section; template renders with no silent gaps.
- Runs entirely offline on committed sample runs.

## 7. Repository & Quality Standards

- **Layout**: single uv-managed distribution; import packages `core`, `telemetry`, `mcp_server`, `orchestrator`, `reports`, `forecast`, `cli` under `src/`; console script `suite`; committed `uv.lock`; `.python-version` = 3.12.
- **Quality gates**: ruff (lint + format), pyright, pytest — all wired into `make ci` and GitHub Actions; **CI requires zero secrets**.
- **Makefile targets**: `setup, lint, format, typecheck, test, ci, serve-mcp, mint-token, demo, approve, dashboard, forecast, check-secrets, clean`.
- **Hygiene**: Apache-2.0 + `NOTICE`; `.env` gitignored with `.env.example`; no Authorization values ever persisted to disk; `make check-secrets` in CI; synthetic-only PII; non-affiliation disclaimer in README + NOTICE.
- **Docs**: `docs/mcp_architecture.md`, `docs/a2a_orchestration.md`, `docs/telemetry_contract.md`, `docs/forecast_methodology.md`, ADRs (`docs/adr/`), sample GSI blueprint; Mermaid diagrams throughout; hiring-manager-first README (90-second pitch → architecture diagram → quickstart → sample outputs).
- **Committed evidence**: `data/sample_runs/` (real-run telemetry, state, dashboard) + `examples/` (sample blueprint, forecast.json, dashboard) so reviewers see full value without running anything.

## 8. Demo Script (reviewer path)

```bash
make setup                                   # uv sync + .env from example
make test                                    # full offline suite: governance, engine, forecast
make serve-mcp                               # terminal 1: governed MCP server on :8765
make demo GOAL="Hire a Staff Engineer in Q3 for $190k"   # terminal 2: live agents → pauses at approval
suite approve <run_id>                       # human gate → governed commit → dashboard
suite forecast --runs data/sample_runs --seats 10000 --mode production
```

(No API key? `make test` + committed `examples/` show every artifact; Module 1 and Module 3 run fully offline.)

## 9. Global Definition of Done

1. `make ci` green locally and in GitHub Actions (no secrets).
2. All module acceptance criteria (§4.6, §5.6, §6.5) pass.
3. Fresh-clone quickstart reaches a visible dashboard/forecast in ≤ 5 commands.
4. `data/sample_runs/` + `examples/` contain artifacts from real live runs (approved + denied paths).
5. Secrets scan clean; disclaimer present; every benchmark figure provenance-tagged.

## Appendix A — Changelog from v1.0

| # | v1 said | v2 says | Why |
|---|---|---|---|
| 1 | "Field-Level Encryption" | Per-role field **redaction/masking** policy (+ deterministic SSN tokenization) | v1 described redaction, not encryption; naming it correctly matters in a security review |
| 2 | "structured 403 Unauthorized payload" | Transport 401 for authN only; in-band `ToolResponse.error` envelope (`AUTHZ_DENIED`…) for authZ/policy | 403≠401; MCP tools return results, not HTTP codes; the calling LLM must be able to read denials |
| 3 | MCP audit logs capture `input_tokens` | Server logs `request_bytes/response_bytes`; token/cost fields live on M2 `agent_turn` events; M3 joins on `trace_id` | The MCP server cannot see LLM token usage — only the agent runtime can |
| 4 | 3 tools | 5 tools (+ `get_compensation_grade`, `commit_headcount_request`) | The workflow needs band lookups for *new* positions and a gated write for HITL to protect |
| 5 | "A2A JSON message schema" (undefined) | A2A-*inspired* typed envelope with task lifecycle, honestly documented as not spec-compliant | A2A is a real Linux Foundation protocol; claiming it loosely would look naive |
| 6 | HITL "CLI/Webhook prompt" (no state design) | Persisted `input_required` state + approve/deny CLI + `can_use_tool` SDK gate + server-side scope — three independent controls | Pause/resume must survive process exit; defense in depth is the demo |
| 7 | "Models monthly token burn" (no math) | Explicit formulas (§6.3) + `AssumptionRegistry` provenance + pricing/tier configs with `as_of` | A forecast without stated math/assumptions is not defensible to a CXO |
| 8 | No data/identity spec | Full Workday-shaped synthetic data model + role/scope matrix + dev JWT issuer | The foundation every module runs on |
| 9 | (implicit) mixed structure inconsistencies | Single authoritative layout (§7); `templates/`, `src/reports/` reconciled | v1's tree omitted its own deliverables |
| 10 | No license/CI-secrets/PII policy | Apache-2.0, keyless CI, SSA-invalid SSNs, secrets scan, non-affiliation disclaimer | Public-repo hygiene for a job-application showcase |
