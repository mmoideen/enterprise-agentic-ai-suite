"""Governance middleware: transport auth, the governed pipeline, and audit."""

from mcp_server.middleware.audit import emit_tool_span, get_audit_writer, set_audit_writer
from mcp_server.middleware.auth import AuthMiddleware, current_principal, set_principal
from mcp_server.middleware.pipeline import (
    DomainNotFound,
    DomainValidationError,
    PolicyViolation,
    RowAccessDenied,
    governed,
)

__all__ = [
    "AuthMiddleware",
    "DomainNotFound",
    "DomainValidationError",
    "PolicyViolation",
    "RowAccessDenied",
    "current_principal",
    "emit_tool_span",
    "get_audit_writer",
    "governed",
    "set_audit_writer",
    "set_principal",
]
