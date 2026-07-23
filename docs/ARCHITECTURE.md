# Architecture — the global ecosystem view

How the three modules and the shared foundations compose into one system (PRD §1, §3).
Module-level detail lives in [`mcp_architecture.md`](mcp_architecture.md) (Module 1),
[`a2a_orchestration.md`](a2a_orchestration.md) (Module 2), and
[`forecast_methodology.md`](forecast_methodology.md) (Module 3); decision rationale in
[`adr/`](adr/). This document covers what none of them owns: the boundaries between
them.

## Module boundaries and dependency rules

| Package | Owns | May import | Must never |
|---|---|---|---|
| `core` | Synthetic data model + `DataStore`, identity (roles × scopes, `Principal`), JWT issuer/verifier, redaction policy, error envelope | stdlib, pydantic, pyjwt | import any module package |
| `telemetry` | The frozen event contract (`tool_span`, `agent_turn`), JSONL writer/parser, per-run stats | `core` (none today), pydantic | know about MCP, SDKs, or HTTP |
| `mcp_server` (M1) | Five governed tools, ASGI auth middleware, governance pipeline, audit emission | `core`, `telemetry`, `mcp`/FastMCP, starlette | **observe LLM token counts** — server events carry `request_bytes`/`response_bytes` only |
| `orchestrator` (M2) | Deterministic engine, A2A schema, HITL gate, agent adapters | `core`, `telemetry`, `claude_agent_sdk` (adapter only, lazy) | let an LLM own control flow |
| `reports` | CXO value dashboard | `telemetry`, `orchestrator` state | invent numbers — every row is `[measured]` or `[assumption]` |
| `forecast` (M3) | Pricing, forecast math, capacity analysis, blueprint rendering | `telemetry` (parsed runs), jinja2 | call an API — it runs entirely offline on recorded JSONL |
| `cli` | The `suite` console script | everything above | contain logic beyond flag parsing and presentation |

Three rules do most of the architectural work:

1. **The server never sees token counts.** An MCP server cannot observe LLM usage —
   only the agent runtime can — so `tool_span` events carry payload byte sizes and
   token/cost fields exist exclusively on `agent_turn` events (PRD §3.4, corrected from
   v1). Any design that had the server "logging tokens" would be logging fiction.
2. **The engine never imports an SDK.** `orchestrator/engine.py` routes typed
   `A2AEnvelope`s through the `AgentAdapter` protocol (`agents/base.py`) and validates
   what comes back. The live adapter (`agents/sdk_adapter.py`) lazy-imports
   `claude_agent_sdk` inside `handle()`, so the engine's full state machine — including
   failure and gate paths — runs in CI against deterministic fakes with zero SDK
   involvement.
3. **The forecast joins on `trace_id`.** Module 3 consumes nothing but recorded JSONL:
   agent-side token/cost quantities from `agent_turn`, governance evidence from
   `tool_span`, correlated by the shared trace id. It has no runtime coupling to
   Modules 1–2 at all — deleting both would not break a forecast over committed runs.

Three contracts are **frozen** (documented in their module docstrings): the
`ToolResponse` error envelope (`core/errors.py`), the telemetry event schemas
(`telemetry/events.py`), and the A2A message schema
(`orchestrator/protocols/a2a_schema.py`). Everything else can move; these coordinate.

## The full headcount-approval flow

One run of *"Hire a Staff Engineer in Q3 for $190k"*, annotated with the identity each
hop presents. Four agents, four different JWTs — which is the point.

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant CLI as suite CLI
    participant Eng as Engine (deterministic)
    participant Orc as orchestrator agent
    participant HR as hr_specialist
    participant Fin as finance_specialist
    participant Srv as Governed MCP server
    participant Com as committer
    participant Led as Ledger (JSONL)

    User->>CLI: suite demo "Hire a Staff Engineer in Q3 for $190k"
    CLI->>Eng: start(goal) — boots MCP server subprocess, sets trace_id
    Eng->>Orc: task_request (goal text)
    Note over Orc: no MCP tools, no token
    Orc-->>Eng: HeadcountRequest (typed DataPart)
    Eng->>HR: task_request (HeadcountRequest)
    HR->>Srv: get_compensation_grade — Bearer JWT role=hr_partner + X-Trace-Id
    Srv-->>HR: ToolResponse (band min/mid/max) + tool_span audited
    HR-->>Eng: HRFindings (level_valid, comp_within_band)
    Eng->>Fin: task_request (HeadcountRequest + HRFindings)
    Fin->>Srv: query_financial_variance — Bearer JWT role=finance_analyst + X-Trace-Id
    Srv-->>Fin: ToolResponse (budget, remaining) + tool_span audited
    Fin-->>Eng: FinanceFindings (budget_available, remaining_budget)
    Eng->>Eng: task → input_required, persist state.json (atomic)
    Eng-->>User: approval panel printed — process exits
    User->>CLI: suite approve <run_id> (or deny --reason)
    CLI->>Eng: resume(run_id) — reads ApprovalDecision from disk
    Eng->>Com: task_request (HeadcountRequest + ApprovalDecision)
    Note over Com: can_use_tool guard re-reads approval.json per call
    Com->>Srv: commit_headcount_request — Bearer JWT role=cxo + X-Trace-Id
    Srv->>Led: append (idempotent on position_request_id)
    Srv-->>Com: ToolResponse (CommitReceipt) + tool_span audited
    Com-->>Eng: CommitReceipt (ledger_id)
    Eng-->>User: task → completed — CXO dashboard rendered
```

Identity per hop: the orchestrator mints no token (it has no tools); `hr_specialist`,
`finance_specialist`, and `committer` each get a **short-TTL JWT minted for their own
role** at options-build time, carried as `Authorization: Bearer` on every HTTP request.
The commit is triple-gated: the engine will not resume without a persisted
`ApprovalDecision`, the SDK `can_use_tool` callback blocks `commit_*` tools without the
approval artifact on disk, and the server denies any caller lacking the
`headcount.commit` scope (cxo only). Details in
[`a2a_orchestration.md`](a2a_orchestration.md).

The recorded approved run shows the result: one `trace_id`
(`d68f0d332e8f442a9febd421af9c4dae`) spans three `tool_span` events with three
different `caller_role` values and four `agent_turn` events — one cross-process trace
of who did what under which identity, at what token cost.

## Telemetry file topology

```
runs/<run_id>/                      # one directory per run (TELEMETRY_DIR)
├── telemetry-agents.jsonl          # written by the engine process (agent_turn events)
├── telemetry-server.jsonl          # written by the MCP server process (tool_span events)
├── state.json                      # RunState snapshot, rewritten atomically per phase
├── approval.json                   # the human decision (appears at the gate)
├── ledger.jsonl                    # governed commits (server-side, approved runs only)
└── dashboard.md                    # CXO value dashboard (rendered on completion)
```

- **Per-process files, one writer each.** The engine and the server are separate
  processes; giving each its own JSONL file removes interleaved-write hazards without
  locks. `suite demo` exports `TELEMETRY_DIR=<run_dir>` to the server subprocess so
  both files land in the same run directory.
- **Join semantics.** The parser (`telemetry/parser.py`) merges every
  `telemetry-*.jsonl` in a run directory and sorts by timestamp — the fixed-width
  ISO-8601-Z format makes lexicographic order chronological. Events correlate on
  `trace_id` (propagated engine → server via the `X-Trace-Id` header). `tool_span`
  events carry no `run_id` — the server only knows the trace — so a run's id is
  resolved from its `agent_turn` events, falling back to the directory name.
- **Tolerant by design.** Malformed lines are counted, never fatal; foreign files are
  ignored. Recorded log directories are treated as evidence to be read, not state to
  be trusted.

The full field-by-field schema reference is
[`telemetry_contract.md`](telemetry_contract.md).

## Execution model: live-only agents, offline everything else

Module 2 is **live-only** — there is no mock-LLM replay subsystem pretending to be a
demo. The consequences are deliberate:

- **CI runs with zero secrets.** The GitHub Actions workflow runs
  `pytest -m "not live"`: 235 offline tests covering the entire deterministic surface —
  the engine state machine via fake adapters, the governed server via real HTTP against
  real uvicorn (`test_mcp_http_e2e.py` needs no API key; the "agents" there are plain
  MCP clients), redaction, auth, forecast goldens, and the SDK adapter's wiring
  (prompt composition, permission decisions, JSON extraction) via
  `test_live_wiring_offline.py`.
- **Two live smoke tests** (`test_live_smoke.py`, marked `live`) run the real SDK
  against the real API; they skip unless `CLAUDE_LIVE_TESTS=1` and are excluded from
  CI.
- **Real runs are committed as evidence.** `data/sample_runs/` holds the artifacts of
  actual live executions — approved and denied — so a reviewer sees full results
  (telemetry, state, approval, ledger, dashboard) without spending a cent. The
  forecast engine and value dashboard run offline against them, which is also why the
  suite's economics claims are reproducible: the numbers derive from files in the
  repo, not from a run you have to take on faith.

The alternative — faking agent output in the demo path — would make the orchestration
demo self-refuting: a workflow showcase that never exercises the thing it showcases.
Fakes belong in tests, where determinism is the point; evidence belongs in committed
artifacts, where provenance is the point.
