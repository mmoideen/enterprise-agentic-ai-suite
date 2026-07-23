"""Unified telemetry contract: the two JSONL event kinds every module speaks.

FROZEN CONTRACT — coordinate before changing; Modules 1-3 all depend on it.

Module 1 (MCP server) emits ``tool_span`` events — one per tool invocation,
*including denials*. Module 2 (agent runtime) emits ``agent_turn`` events —
one per delegated agent task. Module 3 joins the two kinds on ``trace_id``.

Layering rule (PRD §3.4): the MCP server cannot observe LLM token usage, so
``tool_span`` carries payload byte sizes; token and cost fields exist only on
``agent_turn``.

Timestamps are ISO 8601 UTC strings with millisecond precision and a ``Z``
suffix (e.g. ``2026-07-23T14:03:22.114Z``); helpers live in
``telemetry.context``.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, TypeAdapter

SCHEMA_VERSION = "1.0"

AuthzDecision = Literal["allow", "deny_scope", "deny_policy", "unauthenticated", "error"]
Transport = Literal["streamable_http", "stdio"]

_TRACE_ID = Field(pattern=r"^[0-9a-f]{32}$", description="W3C-style 32-hex trace id")
_SPAN_ID = Field(pattern=r"^[0-9a-f]{16}$", description="W3C-style 16-hex span id")


class ToolSpanEvent(BaseModel):
    """Governance-side record of one MCP tool invocation (Module 1)."""

    schema_version: str = SCHEMA_VERSION
    event_type: Literal["tool_span"] = "tool_span"
    trace_id: str = _TRACE_ID
    span_id: str = _SPAN_ID
    parent_span_id: str | None = None
    ts: str
    caller_sub: str
    caller_role: str
    tool_name: str
    authz_decision: AuthzDecision
    error_code: str | None = None
    redacted_fields: list[str] = Field(default_factory=list)
    latency_ms: float
    request_bytes: int
    response_bytes: int
    transport: Transport
    session_id: str | None = None


class AgentTurnEvent(BaseModel):
    """Agent-runtime record of one delegated agent task (Module 2).

    One event aggregates one task, which may span several model turns
    (``num_model_turns``) — per-turn token splits would be fiction, so the
    schema does not pretend to have them.
    """

    schema_version: str = SCHEMA_VERSION
    event_type: Literal["agent_turn"] = "agent_turn"
    trace_id: str = _TRACE_ID
    span_id: str = _SPAN_ID
    parent_span_id: str | None = None
    ts: str
    run_id: str
    workflow: str
    agent_name: str
    model: str
    task_index: int
    num_model_turns: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float
    latency_ms: float
    num_tool_calls: int = 0
    stop_reason: str | None = None


TelemetryEvent = Annotated[ToolSpanEvent | AgentTurnEvent, Field(discriminator="event_type")]

EVENT_ADAPTER: TypeAdapter[TelemetryEvent] = TypeAdapter(TelemetryEvent)


def event_to_json_line(event: ToolSpanEvent | AgentTurnEvent) -> str:
    """Serialize an event as a single compact JSON line (no trailing newline)."""
    return event.model_dump_json()


def event_from_json_line(line: str) -> TelemetryEvent:
    """Parse and validate one JSONL line into a typed event.

    Raises ``pydantic.ValidationError`` on schema mismatch — callers that
    need tolerance (the parser) catch and count.
    """
    return EVENT_ADAPTER.validate_json(line)
