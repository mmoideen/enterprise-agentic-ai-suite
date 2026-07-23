# Module 2 — A2A Workflow Orchestrator

How the orchestrator (`src/orchestrator/`) runs the headcount-and-budget approval
workflow: a deterministic Python engine owns control flow, specialist Claude agents own
reasoning, and a human owns the decision (PRD §5). *LLMs reason; they never own control
flow.*

## Topology: one SDK client per specialist, one JWT per role

Each specialist is an independent Claude Agent SDK session with its **own role-scoped
identity** to the shared Module 1 server (`agents/factory.py`):

| Agent | Fixture persona | JWT role | MCP tools allowed | Returns |
|---|---|---|---|---|
| `orchestrator` | EMP-1004 | — (no tools, no token minted) | none | `HeadcountRequest` |
| `hr_specialist` | EMP-1002 | `hr_partner` | `mcp__hcm__get_compensation_grade` | `HRFindings` |
| `finance_specialist` | EMP-1003 | `finance_analyst` | `mcp__hcm__query_financial_variance` | `FinanceFindings` |
| `committer` | EMP-1001 | `cxo` | `mcp__hcm__commit_headcount_request` (guarded) | `CommitReceipt` |

Each delegated task is an isolated `claude_agent_sdk.query()` invocation with per-agent
`ClaudeAgentOptions` (`agents/sdk_adapter.py`): a short-TTL (15-minute) JWT is minted
for the agent's role at options-build time and rides `Authorization: Bearer` in that
agent's MCP server config, along with the run's `X-Trace-Id`. Every agent also gets
`tools=[]` (no built-in Bash/Read/etc.), `setting_sources=[]` and
`strict_mcp_config=True` — an agent can never inherit the local user's config or MCP
servers.

**The rejected alternative — `AgentDefinition` subagents — would kill the zero-trust
demo.** The SDK can define specialists as subagents inside a single client session, but
subagents share the parent session's MCP server configuration, and the JWT lives in
that configuration's HTTP headers. One session, one `Authorization` header, one
identity: the server would see every "specialist" as the same principal, the audit
trail would show one caller, and the per-role redaction story — the reason Module 1
exists — would be unprovable. Delegation to subagents also happens through free-text
Task-tool prompts, which dissolves the typed envelope contract below into prose. Full
rationale in [ADR-0002](adr/0002-agent-topology-separate-clients.md).

The engine sees none of this. It routes envelopes through the `AgentAdapter` protocol
(`agents/base.py`) — `handle(envelope) -> (envelope, TurnUsage)` — and CI exercises the
whole state machine with deterministic fake adapters. The SDK is lazy-imported inside
`handle()`, so every wiring decision (prompt composition, permission logic, JSON
extraction) is unit-tested offline in `tests/test_live_wiring_offline.py`.

## The A2A-inspired message protocol

`protocols/a2a_schema.py` defines the envelope the engine routes. Its docstring states
the honesty policy, verbatim:

> this protocol is *modeled on* the open A2A protocol's concepts — task lifecycle,
> messages with parts, artifacts — to demonstrate structured agent-to-agent
> communication. It does NOT claim A2A spec compliance: there are no agent cards and no
> JSON-RPC transport. The deterministic orchestration engine routes envelopes
> in-process.

A2A is a real Linux Foundation protocol; claiming compliance loosely would be worse
than not claiming it (PRD Appendix A, item 5). What the schema does take from A2A's
concept set:

- **Task lifecycle** — `TaskState` with an explicit legal-transition table
  (`VALID_TRANSITIONS`); the engine refuses illegal transitions rather than papering
  over them.
- **Messages with parts** — `Part = TextPart | DataPart` (discriminated union). Typed
  payloads (`HeadcountRequest`, `HRFindings`, `FinanceFindings`, `ApprovalDecision`,
  `CommitReceipt`) travel as `DataPart`s whose `schema_name` names the Pydantic model;
  `parse_data_part` refuses a part whose declared schema doesn't match the expected
  model.
- **Artifacts** — each agent's validated result is appended to the task as a named
  `Artifact`, so the task history is a complete, replayable record (the committed
  `state.json` files show this in full).

Money fields are `Decimal` end-to-end — float arithmetic has no place in compensation
or budget figures.

## Task lifecycle

```mermaid
stateDiagram-v2
    [*] --> submitted
    submitted --> working: first task delegated
    submitted --> failed
    working --> working: next specialist task
    working --> input_required: FinanceFindings recorded — human gate
    working --> completed: CommitReceipt recorded
    working --> failed: adapter error / malformed payload
    input_required --> working: suite approve — resume to commit
    input_required --> failed: suite deny — rationale recorded
    completed --> [*]
    failed --> [*]
```

A deliberate engine rule: specialist findings that fail validation (level invalid, comp
out of band, budget unavailable) are surfaced as **flags at the approval gate** — they
never auto-fail the run. Deciding on flagged requests is precisely the human's job
(`engine.gate_flags`).

## The human-in-the-loop gate: three independent controls

Defense in depth is the demo — each control blocks the commit on its own (PRD §5.4).

**Control 1 — engine persistence.** After Finance findings, the task transitions to
`input_required`, the full `RunState` is persisted atomically (same-directory tmp file
+ `os.replace`, so a concurrent reader never sees a torn file), a Rich approval panel
prints the request, both verdicts, and all flags — and the process **exits**. `suite
approve <run_id>` / `suite deny <run_id> --reason "..."` record an `ApprovalDecision`
to `approval.json` and resume: deny ends the run `failed` with the rationale; approve
routes the commit task. Resume is crash-safe and approve is idempotent — re-running
`approve` on a completed run short-circuits without routing envelopes, and the server
commit is idempotent on `position_request_id`, so a crash-and-retry cannot double-book
headcount.

**Control 2 — the SDK `can_use_tool` guard.** The committer runs with
`permission_mode="default"` and an **empty** `allowed_tools`, so every tool call
evaluates to "ask" and is routed to the `can_use_tool` callback, which consults the
engine-installed commit guard: any `commit_*` tool is allowed only if a valid,
**approved** `ApprovalDecision` exists on disk for this run — re-read on every call.
Even a prompt-injected committer cannot commit without the human artifact. Two SDK
gotchas are load-bearing here (verified against claude-agent-sdk 0.2.126):

- *The shadowing gotcha.* Listing a tool in `allowed_tools` pre-approves it and
  **shadows the callback** — the SDK emits `CanUseToolShadowedWarning` for exactly this
  misconfiguration. A committer with `allowed_tools=["mcp__hcm__commit_headcount_request"]`
  would bypass its own guard; hence the empty list.
- `can_use_tool` requires a streaming-mode prompt (the SDK raises `ValueError` on a
  plain string), so the guarded path sends the prompt as a one-item async generator and
  registers a no-op `PreToolUse` hook to keep the control-protocol channel open for the
  permission round trip.

The guard itself is pure Python over the run directory (`hitl/gate.py`, SDK-free) and
fails closed: no decision, a denial, or an unreadable record all block. The
non-committer specialists use the opposite configuration — `permission_mode="dontAsk"`
plus an exact `allowed_tools` list — the least-permissive mode that runs headlessly:
listed tools never prompt, unlisted tools are denied deterministically instead of
hanging on an interactive prompt that cannot appear.

**Control 3 — server-side scope.** `commit_headcount_request` requires the
`headcount.commit` scope, held only by `cxo`. Every other role is denied server-side
with an in-band `AUTHZ_DENIED`, whatever the client-side state — the server does not
trust the orchestrator.

## Strict-JSON payload contract (and the one retry)

Every agent's system prompt (`agents/prompts.py`) embeds the exact JSON schema of the
payload it must return, rendered from the frozen Pydantic models, plus the shared
envelope note explaining `ToolResponse{ok, data, error}` so agents can reason about
in-band denials. The output contract is: **only** a JSON object, no fences, no prose.

The adapter still assumes the model will sometimes miss:

1. `extract_json_object` scans the reply for the first balanced `{...}` block
   (string- and escape-aware), tolerating fences and surrounding prose.
2. The extracted object is validated against the expected payload model.
3. On failure, exactly **one retry**: a fresh query whose prompt carries the previous
   output and the validation errors (`query()` is stateless; there is no cheaper
   same-session continuation for a one-shot run). A second failure raises — the engine
   marks the run `failed` rather than guessing.

Both attempts' token usage is summed into the task's single `agent_turn` event, so a
retry is visible in the telemetry as cost, not hidden. The engine independently
re-validates the returned `DataPart` against the expected schema before accepting it —
the adapter is not trusted either.

## How the recorded sample runs were produced

The committed runs under `data/sample_runs/` are real live executions (2026-07-23,
Claude Agent SDK riding a Claude Code login; the model resolved to `claude-sonnet-5`):

- **`run_demo_approved`** — `suite demo "Hire a Staff Software Engineer in Q3 for
  $190,000 in Platform Engineering"`, then `suite approve <run_id>`. HR validated
  IC5 against the SWE-IC5 band; Finance found CC-4100 had $650k remaining; the human
  approved; the committer wrote ledger entry `led_b5343da61f79`. Total measured cost
  $0.0440 with 82.8% of prompt tokens served from cache; the dashboard in the run
  directory renders the full accounting.
- **`run_demo_denied`** — same goal targeted at Mobile Engineering (CC-4200), then
  `suite deny <run_id> --reason "..."`. Finance flagged `finance: insufficient
  remaining budget` — $50,000 remaining against the $190,000 ask — and the human
  denial ended the run `failed` with the rationale persisted in `approval.json` and
  `state.json`. No ledger file exists for this run: nothing was committed.

The directories were renamed to stable names (`run_demo_approved`, `run_demo_denied`)
for the repo; the internal run ids (`run_20260723_221111`, `run_20260723_221618`) are
preserved in every artifact. The telemetry parser resolves a run's id from its
`agent_turn` events, not the directory name, so the rename is inert to Module 3.

Inspect them without an API key:

```bash
TELEMETRY_DIR=data/sample_runs uv run suite status run_demo_approved
```
