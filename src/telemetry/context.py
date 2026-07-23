"""Trace context: ids, timestamps, and ambient propagation helpers (PRD §3.4).

Trace ids are W3C-style 32-hex strings, propagated Module 2 → Module 1 via the
``X-Trace-Id`` header; span ids are 16-hex. Timestamps are ISO 8601 UTC with
exactly millisecond precision and a ``Z`` suffix (``2026-07-23T14:03:22.114Z``)
— fixed-width, so lexicographic order *is* chronological order and the parser
can sort merged JSONL streams by plain string comparison.

The two ``ContextVar``s let the orchestrator set the active trace once per run
and have every emitter (agent adapter, HTTP client middleware) pick it up
without threading arguments through call stacks.
"""

import uuid
from contextvars import ContextVar
from datetime import UTC, datetime

_TS_FORMAT = "%Y-%m-%dT%H:%M:%S.%f"


def new_trace_id() -> str:
    """Fresh 32-hex trace id (matches the frozen ``^[0-9a-f]{32}$`` contract)."""
    return uuid.uuid4().hex


def new_span_id() -> str:
    """Fresh 16-hex span id (matches the frozen ``^[0-9a-f]{16}$`` contract)."""
    return uuid.uuid4().hex[:16]


def now_ts() -> str:
    """Current UTC time as ISO 8601 with exactly millisecond precision + ``Z``.

    Microseconds are truncated (not rounded) to three digits so the string is
    always 24 characters wide.
    """
    return datetime.now(UTC).strftime(_TS_FORMAT)[:-3] + "Z"


def parse_ts(ts: str) -> datetime:
    """Parse a ``now_ts``-format timestamp into an aware UTC ``datetime``.

    Accepts any ISO 8601 string ``datetime.fromisoformat`` understands
    (including the ``Z`` suffix); naive inputs are assumed to be UTC.
    """
    parsed = datetime.fromisoformat(ts)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


current_trace_id: ContextVar[str | None] = ContextVar("current_trace_id", default=None)
current_parent_span_id: ContextVar[str | None] = ContextVar("current_parent_span_id", default=None)


def get_trace_id_or_new() -> str:
    """Return the ambient trace id, generating (and setting) one if unset."""
    existing = current_trace_id.get()
    if existing is not None:
        return existing
    trace_id = new_trace_id()
    current_trace_id.set(trace_id)
    return trace_id


def set_trace_id(trace_id: str | None) -> None:
    """Set (or clear, with ``None``) the ambient trace id."""
    current_trace_id.set(trace_id)


def get_parent_span_id() -> str | None:
    """Return the ambient parent span id, if any."""
    return current_parent_span_id.get()


def set_parent_span_id(span_id: str | None) -> None:
    """Set (or clear, with ``None``) the ambient parent span id."""
    current_parent_span_id.set(span_id)
