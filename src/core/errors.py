"""Structured error and response envelope shared by every governed tool.

FROZEN CONTRACT — coordinate before changing; Modules 1-3 all depend on it.

Design rule (PRD §4.4): transport-level HTTP 401 is reserved for
*authentication* failures only. Everything after authentication —
authorization, policy, validation, domain errors — travels in-band as a
``ToolResponse`` with ``ok=False`` so the calling LLM can read the denial
and reason about it. Error messages are static and safe: no filesystem
paths, no stack traces, no fixture internals.
"""

from enum import StrEnum

from pydantic import BaseModel


class ErrorCode(StrEnum):
    """Machine-readable outcome codes for governed tool calls."""

    AUTHZ_DENIED = "AUTHZ_DENIED"
    POLICY_VIOLATION = "POLICY_VIOLATION"
    NOT_FOUND = "NOT_FOUND"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class ToolError(BaseModel):
    """Safe, structured error payload.

    ``correlation_id`` equals the ``span_id`` of the audit event emitted for
    the same call, so a support ticket can be joined to the audit trail
    without leaking any internal state.
    """

    code: ErrorCode
    message: str
    remediation: str | None = None
    correlation_id: str


class ToolResponse[T](BaseModel):
    """Envelope returned by every governed MCP tool.

    The JSON-RPC layer always sees a *successful* tool result; this envelope
    is the actual contract. Exactly one of ``data`` / ``error`` is set.
    """

    ok: bool
    data: T | None = None
    error: ToolError | None = None

    @classmethod
    def success(cls, data: T) -> "ToolResponse[T]":
        return cls(ok=True, data=data)

    @classmethod
    def failure(
        cls,
        code: ErrorCode,
        message: str,
        correlation_id: str,
        remediation: str | None = None,
    ) -> "ToolResponse[T]":
        return cls(
            ok=False,
            error=ToolError(
                code=code,
                message=message,
                remediation=remediation,
                correlation_id=correlation_id,
            ),
        )
