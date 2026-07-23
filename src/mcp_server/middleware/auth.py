"""Transport authentication: pure-ASGI bearer-JWT middleware (PRD §4.5).

Every HTTP request except ``/healthz`` must present ``Authorization: Bearer
<jwt>``. Verification failures are the *only* transport-level errors (HTTP
401 + ``WWW-Authenticate: Bearer``); everything after authentication travels
in-band in the ``ToolResponse`` envelope. The 401 body carries a reason
category only — never the token, its claims, or any internal detail.

The verified :class:`~core.identity.Principal` is published through a
``ContextVar`` set per request *before* the downstream ASGI app runs, so the
tool-execution tasks the MCP session manager spawns inherit it (task context
is copied at spawn). The stdio transport sets the same var once at startup.
"""

import json
import re
import time
from contextvars import ContextVar

from starlette.types import ASGIApp, Receive, Scope, Send

from core.identity import Principal
from core.tokens.issuer import TokenInvalidError, verify
from mcp_server.middleware.audit import emit_tool_span
from telemetry.context import current_parent_span_id, current_trace_id, new_trace_id

_TRACE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_SPAN_ID_RE = re.compile(r"^[0-9a-f]{16}$")

_current_principal: ContextVar[Principal | None] = ContextVar("mcp_principal", default=None)


def current_principal() -> Principal | None:
    """The authenticated caller for the active request (or pinned stdio identity)."""
    return _current_principal.get()


def set_principal(principal: Principal | None) -> None:
    """Set (or clear, with ``None``) the ambient principal."""
    _current_principal.set(principal)


class AuthMiddleware:
    """ASGI wrapper enforcing bearer-JWT authentication on every path but ``/healthz``."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") == "/healthz":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }

        supplied_trace = headers.get("x-trace-id", "")
        trace_id = supplied_trace if _TRACE_ID_RE.fullmatch(supplied_trace) else new_trace_id()

        # The caller's span (the orchestrator's agent turn) parents every
        # tool_span audited for this request; invalid values are ignored.
        supplied_span = headers.get("x-span-id", "")
        parent_span_id = supplied_span if _SPAN_ID_RE.fullmatch(supplied_span) else None

        scheme, _, token = headers.get("authorization", "").partition(" ")
        token = token.strip()

        principal: Principal | None = None
        reason = "missing_token"
        if scheme.lower() == "bearer" and token:
            try:
                principal = verify(token, transport="streamable_http")
            except TokenInvalidError as exc:
                reason = exc.reason

        prior_trace = current_trace_id.get()
        prior_parent_span = current_parent_span_id.get()
        prior_principal = _current_principal.get()
        current_trace_id.set(trace_id)
        current_parent_span_id.set(parent_span_id)
        try:
            if principal is None:
                await self._reject(send, reason, started)
                return
            _current_principal.set(principal)
            await self.app(scope, receive, send)
        finally:
            _current_principal.set(prior_principal)
            current_parent_span_id.set(prior_parent_span)
            current_trace_id.set(prior_trace)

    async def _reject(self, send: Send, reason: str, started: float) -> None:
        """Send the minimal 401 and audit the unauthenticated attempt."""
        body = json.dumps({"error": "unauthorized", "detail": reason}).encode()
        emit_tool_span(
            tool_name="transport_auth",
            authz_decision="unauthenticated",
            caller_sub="anonymous",
            caller_role="anonymous",
            error_code="AUTHZ_DENIED",
            latency_ms=round((time.perf_counter() - started) * 1000, 3),
            request_bytes=0,
            response_bytes=len(body),
            transport="streamable_http",
        )
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"www-authenticate", b"Bearer"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
