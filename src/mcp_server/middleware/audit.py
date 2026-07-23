"""Audit sink for the governed MCP server (PRD §3.4, §4.3).

Every tool invocation — including every denial and every transport-level
authentication failure — appends exactly one ``tool_span`` event to the
server telemetry file. The writer is module-cached; tests redirect it into
a tmp dir via :func:`set_audit_writer`.
"""

from collections.abc import Sequence

from core.config import get_settings
from telemetry.context import get_parent_span_id, get_trace_id_or_new, new_span_id, now_ts
from telemetry.events import AuthzDecision, ToolSpanEvent, Transport
from telemetry.writer import TelemetryWriter

_writer: TelemetryWriter | None = None


def get_audit_writer() -> TelemetryWriter:
    """The process-wide audit writer (``<telemetry_dir>/telemetry-server.jsonl``)."""
    global _writer
    if _writer is None:
        _writer = TelemetryWriter(get_settings().telemetry_dir / "telemetry-server.jsonl")
    return _writer


def set_audit_writer(writer: TelemetryWriter | None) -> None:
    """Override (or with ``None`` reset) the audit writer; used by tests."""
    global _writer
    _writer = writer


def emit_tool_span(
    *,
    tool_name: str,
    authz_decision: AuthzDecision,
    caller_sub: str,
    caller_role: str,
    latency_ms: float,
    request_bytes: int,
    response_bytes: int,
    transport: Transport,
    error_code: str | None = None,
    redacted_fields: Sequence[str] = (),
    span_id: str | None = None,
    session_id: str | None = None,
) -> str:
    """Emit one ``tool_span`` event, filling trace/span/ts from ambient context.

    Returns the span id used, which doubles as the envelope ``correlation_id``.
    """
    span = span_id if span_id is not None else new_span_id()
    event = ToolSpanEvent(
        trace_id=get_trace_id_or_new(),
        span_id=span,
        parent_span_id=get_parent_span_id(),
        ts=now_ts(),
        caller_sub=caller_sub,
        caller_role=caller_role,
        tool_name=tool_name,
        authz_decision=authz_decision,
        error_code=error_code,
        redacted_fields=list(redacted_fields),
        latency_ms=latency_ms,
        request_bytes=request_bytes,
        response_bytes=response_bytes,
        transport=transport,
        session_id=session_id,
    )
    get_audit_writer().emit(event)
    return span
