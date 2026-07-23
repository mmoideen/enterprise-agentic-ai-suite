# Module 1 — Governed MCP Server Architecture

The MCP server (`src/mcp_server/`) simulates an enterprise HCM/Financials platform where
zero-trust enforcement happens **at the MCP layer**: authenticate the caller, authorize per
tool call, redact per role, audit everything — while returning errors the calling LLM can
actually reason about (PRD §4).

## Request lifecycle

```mermaid
sequenceDiagram
    autonumber
    participant Agent as Agent (MCP client)
    participant Auth as AuthMiddleware (ASGI)
    participant Scope as Scope gate
    participant Policy as Row/business policy
    participant Handler as Domain handler
    participant Redact as Field redaction
    participant Audit as Audit writer
    Agent->>Auth: POST /mcp (Authorization: Bearer JWT, X-Trace-Id)
    alt missing / invalid / expired JWT
        Auth->>Audit: tool_span(transport_auth, unauthenticated)
        Auth-->>Agent: HTTP 401 + WWW-Authenticate: Bearer
    else verified
        Auth->>Scope: Principal (sub, role, scopes) via ContextVar
        alt required scope missing
            Scope->>Audit: tool_span(deny_scope, AUTHZ_DENIED)
            Scope-->>Agent: envelope ok=false (AUTHZ_DENIED + remediation)
        else scopes ok
            Scope->>Policy: invoke handler
            alt row rule / business rule violated
                Policy->>Audit: tool_span(deny_policy)
                Policy-->>Agent: envelope ok=false (AUTHZ_DENIED | POLICY_VIOLATION)
            else permitted
                Policy->>Handler: pure domain lookup (DataStore)
                Handler->>Redact: payload + (resource, relationship)
                Redact->>Audit: tool_span(allow, redacted_fields[])
                Redact-->>Agent: envelope ok=true (per-role redacted data)
            end
        end
    end
```

Pipeline order inside `@governed` (`middleware/pipeline.py`): principal presence → scope
gate (`core.identity.missing_scopes`) → handler execution with typed domain exceptions →
per-role field redaction (`core.policy.redaction.apply`) → envelope — and a `finally`
block emits **exactly one** `tool_span` per invocation, denials included.

## Error model: transport 401 vs in-band envelope

| Layer | Failure | Surface | Details |
|---|---|---|---|
| Transport (HTTP) | Missing / malformed / expired / tampered / wrong-audience JWT | **HTTP 401** + `WWW-Authenticate: Bearer` | Body is `{"error": "unauthorized", "detail": "<reason category>"}` — category only, never token contents |
| In-band | Caller lacks a required scope | `AUTHZ_DENIED` | `authz_decision=deny_scope`; remediation names the missing scope(s) |
| In-band | Row-level rule (employee → other's comp; expenses for someone else) | `AUTHZ_DENIED` | `authz_decision=deny_policy` |
| In-band | Business policy (expense limits, out-of-band comp) | `POLICY_VIOLATION` | Message names the rule id, e.g. `travel.per_item_limit`, `headcount.comp_out_of_band`; `authz_decision=deny_policy` |
| In-band | Unknown entity | `NOT_FOUND` | `authz_decision=allow` (authorization passed) |
| In-band | Malformed input | `VALIDATION_ERROR` | `authz_decision=allow` |
| In-band | Anything unexpected | `INTERNAL_ERROR` | Static message `"internal error"` — never `str(e)`; `authz_decision=error` |

Every failure envelope carries a `correlation_id` equal to the `span_id` of the audited
event, so a support ticket joins the audit trail without leaking internals. The JSON-RPC
result is always "successful"; the `ToolResponse{ok, data?, error?}` envelope is the
contract. Error bodies never contain stack traces, filesystem paths, fixture internals,
or raw SSN digits (regex-asserted in `tests/test_security_guardrails.py`).

## Redaction behavior (`compensation_profile`, PRD §3.3)

| Viewer → target | salary | equity/bonus | band | ssn | home_address |
|---|---|---|---|---|---|
| any → self | allow | allow | allow | mask_last4 (`***-**-NNNN`) | allow |
| manager → direct report | allow | allow | allow | remove | remove |
| manager → other | band_only (`null`) | remove | allow | remove | remove |
| hr_partner → any | allow | allow | allow | tokenize (`tok_ssn_<16hex>-<last4>`) | allow |
| finance_analyst / cxo → any | band_only (`null`) | remove | allow | remove | remove |
| employee → other | **row-level `AUTHZ_DENIED`** (before field redaction) | | | | |

SSN tokenization is deterministic HMAC-SHA256 — joinable across calls, non-reversible.
`remove` deletes the key entirely (a `finance_analyst` response contains no `ssn` or
`home_address` key at all); every acted-on dotted path is recorded in the audit event's
`redacted_fields`.

## Transports

- **Primary — streamable HTTP** (`build_http_app()`): the JWT rides `Authorization:
  Bearer` on **every request** through a purpose-built pure-ASGI middleware
  (`middleware/auth.py`), so one server concurrently serves many distinct identities —
  the zero-trust demo (`tests/test_mcp_http_e2e.py` proves two clients get two different
  redactions of the same worker from one process). `stateless_http=True`; `/healthz` is
  the only unauthenticated path. `X-Trace-Id` (32-hex) is honored for cross-module trace
  joins; anything else gets a fresh trace id.
- **Secondary — stdio** (`run_stdio()`): the process verifies `MCP_DEV_TOKEN` once at
  startup and pins a single principal for its lifetime. Documented as the weaker mode:
  identity is per-process, not per-request; intended for MCP Inspector and desktop
  clients.

Run it: `suite serve-mcp` (HTTP, default `127.0.0.1:8765`) or `suite serve-mcp
--transport stdio`.

## Telemetry

One `tool_span` per invocation is appended to `<telemetry_dir>/telemetry-server.jsonl`
(schema in `src/telemetry/events.py`, frozen contract §3.4). Sample lines:

```json
{"schema_version":"1.0","event_type":"tool_span","trace_id":"aaaa1111bbbb2222cccc3333dddd4444","span_id":"f6af6bcc6e7b4cd8","parent_span_id":null,"ts":"2026-07-23T20:34:57.927Z","caller_sub":"EMP-1002","caller_role":"hr_partner","tool_name":"get_employee_compensation","authz_decision":"allow","error_code":null,"redacted_fields":["ssn"],"latency_ms":1.842,"request_bytes":28,"response_bytes":412,"transport":"streamable_http","session_id":null}
{"schema_version":"1.0","event_type":"tool_span","trace_id":"74dab1ea0d084b3d8760da57e867a07f","span_id":"94a14684dad7487f","parent_span_id":null,"ts":"2026-07-23T20:34:57.932Z","caller_sub":"EMP-1002","caller_role":"employee","tool_name":"query_financial_variance","authz_decision":"deny_scope","error_code":"AUTHZ_DENIED","redacted_fields":[],"latency_ms":0.214,"request_bytes":58,"response_bytes":221,"transport":"streamable_http","session_id":null}
{"schema_version":"1.0","event_type":"tool_span","trace_id":"59e6e69e22444f11a57112e636d2a303","span_id":"1c2d3e4f5a6b7c8d","parent_span_id":null,"ts":"2026-07-23T20:35:02.110Z","caller_sub":"anonymous","caller_role":"anonymous","tool_name":"transport_auth","authz_decision":"unauthenticated","error_code":"AUTHZ_DENIED","redacted_fields":[],"latency_ms":0.087,"request_bytes":0,"response_bytes":48,"transport":"streamable_http","session_id":null}
```

The server records `request_bytes`/`response_bytes` only — it cannot observe LLM token
usage; token and cost fields live on Module 2's `agent_turn` events, and Module 3 joins
the two streams on `trace_id`.

## The gated write

`commit_headcount_request` is the only write. It requires the `headcount.commit` scope
(cxo only), band-checks `target_comp` against the grade, and appends to a run-local
ledger (`<telemetry_dir>/ledger.jsonl`) — never the fixtures. Commits are idempotent on
`position_request_id`: a replay returns the original receipt without a second ledger
line, which is what makes the orchestrator's crash-safe resume (PRD §5.4) safe to retry.
