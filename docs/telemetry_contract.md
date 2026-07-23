# Telemetry Contract — normative reference

The unified telemetry contract every module speaks (PRD §3.4). The source of truth is
`src/telemetry/events.py` — a **frozen contract**: Modules 1–3 all depend on it, and
changes require cross-module coordination. `schema_version` is `"1.0"`.

Two JSONL event kinds, one join key:

- **`tool_span`** — emitted by Module 1 (the MCP server) for *every* tool invocation,
  denials included.
- **`agent_turn`** — emitted by Module 2 (the agent runtime) once per delegated agent
  task.
- Module 3 joins the two kinds on `trace_id`.

## The layering rule: server = bytes, agents = tokens

The MCP server cannot observe LLM token usage — only the agent runtime can. Therefore
`tool_span` carries payload byte sizes (`request_bytes`/`response_bytes`) and token and
cost fields exist **only** on `agent_turn`. A server-side event claiming token counts
would be fabricated data; the schema makes that impossible by construction (PRD
Appendix A, item 3).

## `tool_span` (Module 1)

Governance-side record of one MCP tool invocation. Exactly one is emitted per call —
allow or deny — from a `finally` block in the governance pipeline, so denials can never
escape audit.

| Field | Type | Semantics |
|---|---|---|
| `schema_version` | str | `"1.0"` |
| `event_type` | literal | `"tool_span"` (discriminator) |
| `trace_id` | str | 32-hex, W3C-style; from `X-Trace-Id` when valid, else freshly generated |
| `span_id` | str | 16-hex; equals the `correlation_id` in the call's error envelope, joining support tickets to audit |
| `parent_span_id` | str \| null | the calling agent turn's `span_id`, propagated via the `X-Span-Id` header; `null` when the caller sends none |
| `ts` | str | ISO 8601 UTC, exactly millisecond precision, `Z` suffix (fixed-width — see below) |
| `caller_sub` | str | authenticated worker id, or `"anonymous"` for unauthenticated attempts |
| `caller_role` | str | authenticated role, or `"anonymous"` |
| `tool_name` | str | governed tool name; `"transport_auth"` for rejected unauthenticated requests |
| `authz_decision` | enum | `allow` \| `deny_scope` \| `deny_policy` \| `unauthenticated` \| `error` |
| `error_code` | str \| null | the envelope's `ErrorCode` on failure (`AUTHZ_DENIED`, `POLICY_VIOLATION`, …); `null` on success |
| `redacted_fields` | list[str] | every dotted field path the redaction layer acted on (including removals) |
| `latency_ms` | float | handler wall time, milliseconds |
| `request_bytes` | int | serialized request payload size |
| `response_bytes` | int | serialized response envelope size |
| `transport` | enum | `streamable_http` \| `stdio` |
| `session_id` | str \| null | reserved; `null` today |

Real line from the committed approved run
(`data/sample_runs/run_demo_approved/telemetry-server.jsonl` — the HR specialist's band
lookup; all identifiers are synthetic and SSNs never appear in telemetry):

```json
{"schema_version":"1.0","event_type":"tool_span","trace_id":"99450c6194164787bb8d117486c12a1f","span_id":"334da9ddcbcc4f88","parent_span_id":"2405d85e55854901","ts":"2026-07-23T22:11:17.925Z","caller_sub":"EMP-1002","caller_role":"hr_partner","tool_name":"get_compensation_grade","authz_decision":"allow","error_code":null,"redacted_fields":[],"latency_ms":1.055,"request_bytes":69,"response_bytes":199,"transport":"streamable_http","session_id":null}
```

## `agent_turn` (Module 2)

Agent-runtime record of one delegated agent task. One event aggregates one task, which
may span several model turns (`num_model_turns`) — per-turn token splits would be
fiction, so the schema does not pretend to have them. When the adapter retries a
malformed payload, both attempts' usage is summed into the same event: retries surface
as cost, not as hidden extra events.

| Field | Type | Semantics |
|---|---|---|
| `schema_version` | str | `"1.0"` |
| `event_type` | literal | `"agent_turn"` (discriminator) |
| `trace_id` | str | 32-hex; same trace as the server spans this task caused |
| `span_id` | str | 16-hex, fresh per event |
| `parent_span_id` | str \| null | reserved for engine-level nesting; `null` today (agent turns are span-tree roots) |
| `ts` | str | ISO 8601 UTC millisecond `Z` (emitted at task completion) |
| `run_id` | str | owning run (e.g. `run_20260723_221111`) — authoritative for run identity |
| `workflow` | str | workflow name (`headcount_approval`) |
| `agent_name` | str | `orchestrator` \| `hr_specialist` \| `finance_specialist` \| `committer` |
| `model` | str | model that served the task (e.g. `claude-sonnet-5`) |
| `task_index` | int | position in the workflow's task sequence |
| `num_model_turns` | int | API requests consumed by the task (Module 3's `q_w` sums this) |
| `input_tokens` | int | uncached input tokens billed |
| `output_tokens` | int | output tokens billed |
| `cache_read_tokens` | int | prompt tokens served from cache |
| `cache_write_tokens` | int | prompt tokens written to cache |
| `cost_usd` | float | cost as reported by the agent runtime |
| `latency_ms` | float | task wall time (model + tool execution only — human wait is excluded by construction) |
| `num_tool_calls` | int | MCP tool invocations the agent made |
| `stop_reason` | str \| null | terminal SDK result subtype (e.g. `success`) |

Real line from the same run
(`data/sample_runs/run_demo_approved/telemetry-agents.jsonl` — the HR specialist's
task, same `trace_id` as the `tool_span` above):

```json
{"schema_version":"1.0","event_type":"agent_turn","trace_id":"99450c6194164787bb8d117486c12a1f","span_id":"2405d85e55854901","parent_span_id":null,"ts":"2026-07-23T22:11:19.886Z","run_id":"run_20260723_221111","workflow":"headcount_approval","agent_name":"hr_specialist","model":"claude-sonnet-5","task_index":1,"num_model_turns":2,"input_tokens":4,"output_tokens":225,"cache_read_tokens":6066,"cache_write_tokens":762,"cost_usd":0.0097788,"latency_ms":5050.188,"num_tool_calls":1,"stop_reason":"success"}
```

## Trace propagation

- Trace ids are 32-hex strings (`^[0-9a-f]{32}$`), span ids 16-hex (`^[0-9a-f]{16}$`)
  — both regex-enforced by the Pydantic models.
- The engine generates one trace id per run and sets it in a `ContextVar`
  (`telemetry/context.py`); the SDK adapters stamp it on every MCP request as the
  **`X-Trace-Id`** header.
- The server's auth middleware honors a syntactically valid `X-Trace-Id` and binds it
  to the request context *before* the downstream app runs; anything else (missing,
  malformed) gets a fresh trace id. An attacker can therefore pollute their own trace,
  not forge someone else's span structure.
- Result: agent-side and server-side events of one run share one trace id across
  process boundaries. In the committed approved run, `d68f0d332e8f442a9febd421af9c4dae`
  joins 4 `agent_turn` and 3 `tool_span` events spanning three caller roles.

## Per-process file convention

One run directory holds one file per writing process:

| File | Writer | Events |
|---|---|---|
| `telemetry-agents.jsonl` | engine process (Module 2) | `agent_turn` |
| `telemetry-server.jsonl` | MCP server process (Module 1) | `tool_span` |

One writer per file eliminates interleaved-write hazards without locks. The writer
(`telemetry/writer.py`) opens in append mode, writes one validated JSON line, and
closes per event — durable after every event. `suite demo` exports
`TELEMETRY_DIR=<run_dir>` to the server subprocess so both files land in the same run
directory.

Timestamps (`telemetry/context.py`) are ISO 8601 UTC with **exactly** millisecond
precision and a `Z` suffix — 24 characters, fixed width — so lexicographic order *is*
chronological order and the parser can sort merged streams by plain string comparison.

## Join semantics (how Module 3 reads this)

The parser (`telemetry/parser.py`) merges every `telemetry-*.jsonl` in a run directory
into one `RunRecord`, sorted by `ts`:

- **Run identity**: `tool_span` events carry no `run_id` (the server only knows the
  trace), so the run's id is the most common `run_id` among its `agent_turn` events,
  falling back to the directory name. This is why renaming a committed run directory
  is inert.
- **Correlation**: events relate through `trace_id`. A well-formed run has exactly one.
- **Tolerance**: malformed lines are counted (`malformed_lines`), never fatal; blank
  lines are skipped; files not matching `telemetry-*.jsonl` are ignored.
- **Aggregation** (`telemetry/stats.py`): token sums, `prompt_tokens = input +
  cache_read + cache_write`, API requests as Σ `num_model_turns`, cost, automated
  duration from `agent_turn`; tool-call and denial counts from `tool_span`. These feed
  the forecast's measured inputs (`P_w`, `O_w`, `q_w`, `h_meas`, `w_frac`, `D_w` — see
  [`forecast_methodology.md`](forecast_methodology.md) §1).
