# ADR-0002 — One SDK client per specialist agent, each with its own role JWT

**Status:** accepted (2026-07-23)

## Context

Module 2 coordinates four agents (orchestrator, HR specialist, Finance specialist,
committer) against the governed MCP server. The Claude Agent SDK offers two natural
topologies:

1. **One client session with `AgentDefinition` subagents** — the parent session defines
   specialists declaratively; the model delegates to them through the Task tool. Less
   orchestration code; the SDK owns the coordination.
2. **A separate SDK client per specialist** — each specialist task is its own
   `claude_agent_sdk.query()` invocation with its own `ClaudeAgentOptions`, and a
   deterministic Python engine owns all routing.

The deciding constraint is identity. The MCP server authenticates callers by the
bearer JWT in the HTTP headers of the client's MCP server configuration
(ADR-0001). Subagents defined inside one session **share the parent session's MCP
server configuration** — and therefore its `Authorization` header. Every "specialist"
would present the same identity.

## Decision

A separate SDK client per specialist, orchestrated by a deterministic engine:

- Each delegated task runs as an isolated `query()` call with per-agent options
  (`src/orchestrator/agents/sdk_adapter.py`). The agent's MCP server config carries a
  **short-TTL JWT minted for that agent's role** at options-build time
  (`hr_partner`, `finance_analyst`, `cxo`; the tool-less orchestrator mints none) plus
  the run's `X-Trace-Id`.
- The engine (`src/orchestrator/engine.py`) owns control flow: task state machine, A2A
  envelope routing, state persistence, telemetry emission. Agents are reached only
  through the `AgentAdapter` protocol; the engine never imports the SDK.
- Isolation hardening on every agent: `tools=[]` (no built-in filesystem/Bash tools),
  `setting_sources=[]` and `strict_mcp_config=True` (never inherit the local user's
  config or MCP servers), `max_turns` capped, and an exact `allowed_tools` list (empty
  for the guarded committer — see the shadowing note in
  [`a2a_orchestration.md`](../a2a_orchestration.md)).

## Consequences

- **The zero-trust demo works.** The recorded approved run's audit trail shows three
  `tool_span` events with three different `caller_role` values against one server on
  one `trace_id` — per-caller authorization demonstrated, not asserted.
- **Typed inter-agent contracts survive.** The engine passes structured
  `DataPart` payloads between agents and validates every result against its expected
  Pydantic schema. With Task-tool subagent delegation, inter-agent communication is
  free-text prompts composed by the model — no schema, no validation seam, no
  deterministic failure handling.
- **Deterministic testability.** Because coordination lives in Python, CI covers the
  full state machine (gate, resume, deny, failure paths) with fake adapters and zero
  API calls; live behavior is confined to the adapter.
- **Cost:** more orchestration code than the subagent route, and each `query()` is a
  stateless one-shot — a validation retry must resend context rather than continue a
  session. Measured impact is modest: the recorded run totals $0.0440 with 82.8% of
  prompt tokens served from cache.
- The per-role JWTs are minted in-process by the dev issuer; a production system would
  fetch per-service credentials from an identity provider. The seam (mint at
  options-build time) is where that would slot in.

## Alternatives considered

- **`AgentDefinition` subagents in one session** — rejected: shared session config
  means shared identity, which collapses the per-caller redaction/audit story Module 1
  exists to prove; delegation is free-text; control flow moves into the model.
- **One shared client re-used with token swapping between tasks** — rejected: identity
  becomes temporal state (whichever token was swapped in last) rather than structural
  per-agent property; a misordered await attributes a call to the wrong principal —
  precisely the class of bug a zero-trust design should make unrepresentable.
- **`ClaudeSDKClient` persistent sessions per specialist** — viable variant of the
  chosen topology (same identity properties); one-shot `query()` per task was chosen
  because each specialist here performs exactly one bounded task per run, and stateless
  invocations keep resume-after-gate trivial (nothing to reconnect).
