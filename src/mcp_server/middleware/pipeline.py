"""The governance pipeline every tool runs through (PRD §4.3, §4.4).

``@governed`` wraps a pure async domain handler and enforces, in order:
principal presence → scope gate → handler execution (typed domain exceptions
map to safe in-band error codes) → per-role field redaction → envelope — and
emits exactly one ``tool_span`` audit event per call, denials included.

The wrapper returns ``ToolResponse.model_dump(mode="json")`` so FastMCP
serves a clean structured-content envelope; the JSON-RPC result is always
"successful" and the envelope is the contract the calling LLM reasons about.
"""

import functools
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any, Concatenate, ParamSpec

from core.config import get_settings
from core.errors import ErrorCode, ToolResponse
from core.identity import Principal, missing_scopes
from core.policy import redaction
from mcp_server.middleware.audit import emit_tool_span
from mcp_server.middleware.auth import current_principal
from telemetry.context import new_span_id
from telemetry.events import AuthzDecision

P = ParamSpec("P")

RedactionSpec = tuple[str, str]
"""``(resource, relationship)`` consumed by ``core.policy.redaction.apply``."""

HandlerResult = tuple[dict[str, Any], RedactionSpec | None]
Handler = Callable[Concatenate[Principal, P], Awaitable[HandlerResult]]
GovernedTool = Callable[P, Awaitable[dict[str, Any]]]


class RowAccessDenied(Exception):
    """Row-level authorization failure (maps to ``AUTHZ_DENIED`` / deny_policy)."""

    def __init__(self, safe_msg: str) -> None:
        super().__init__(safe_msg)


class PolicyViolation(Exception):
    """Business-policy failure; the message always names the violated rule id."""

    def __init__(self, safe_msg: str, rule_id: str) -> None:
        super().__init__(f"{safe_msg}; violates policy rule {rule_id}")
        self.rule_id = rule_id


class DomainNotFound(Exception):
    """Requested entity does not exist (maps to ``NOT_FOUND`` / allow)."""

    def __init__(self, safe_msg: str) -> None:
        super().__init__(safe_msg)


class DomainValidationError(Exception):
    """Input failed domain validation (maps to ``VALIDATION_ERROR`` / allow)."""

    def __init__(self, safe_msg: str) -> None:
        super().__init__(safe_msg)


def governed(
    tool_name: str, required_scopes: frozenset[str]
) -> Callable[[Handler[P]], GovernedTool[P]]:
    """Decorator factory wrapping an async domain handler in the full pipeline.

    The handler receives the authenticated ``Principal`` as its first argument
    and returns ``(payload, redaction_spec | None)``; the wrapper exposes the
    handler's remaining (keyword) parameters as the public tool signature.
    """

    def decorate(handler: Handler[P]) -> GovernedTool[P]:
        @functools.wraps(handler)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> dict[str, Any]:
            started = time.perf_counter()
            span_id = new_span_id()
            principal = current_principal()
            decision: AuthzDecision = "error"
            redacted_fields: list[str] = []
            envelope: ToolResponse[dict[str, Any]] | None = None
            body: dict[str, Any] = {}
            try:
                if principal is None:
                    decision = "unauthenticated"
                    envelope = ToolResponse[dict[str, Any]].failure(
                        ErrorCode.AUTHZ_DENIED,
                        "caller is not authenticated",
                        span_id,
                        remediation="present a valid bearer token",
                    )
                else:
                    missing = missing_scopes(principal, required_scopes)
                    if missing:
                        decision = "deny_scope"
                        envelope = ToolResponse[dict[str, Any]].failure(
                            ErrorCode.AUTHZ_DENIED,
                            "caller lacks required scope",
                            span_id,
                            remediation=f"requires scope(s): {', '.join(sorted(missing))}",
                        )
                    else:
                        decision, redacted_fields, envelope = await _execute(
                            functools.partial(handler, principal, *args, **kwargs),
                            principal,
                            span_id,
                        )
                body = envelope.model_dump(mode="json")
                return body
            finally:
                emit_tool_span(
                    tool_name=tool_name,
                    authz_decision=decision,
                    caller_sub=principal.sub if principal else "anonymous",
                    caller_role=principal.role.value if principal else "anonymous",
                    error_code=(
                        envelope.error.code.value
                        if envelope is not None and envelope.error is not None
                        else None
                    ),
                    redacted_fields=redacted_fields,
                    latency_ms=round((time.perf_counter() - started) * 1000, 3),
                    request_bytes=len(json.dumps(dict(kwargs), default=str)),
                    response_bytes=len(json.dumps(body, default=str)),
                    transport=principal.transport if principal else "streamable_http",
                    span_id=span_id,
                    session_id=None,
                )

        return wrapper

    return decorate


async def _execute(
    run: Callable[[], Awaitable[HandlerResult]],
    principal: Principal,
    span_id: str,
) -> tuple[AuthzDecision, list[str], ToolResponse[dict[str, Any]]]:
    """Run the bound handler and map typed domain exceptions to safe envelopes."""
    failure = ToolResponse[dict[str, Any]].failure
    try:
        payload, spec = await run()
        if spec is not None:
            resource, relationship = spec
            result = redaction.apply(
                resource,
                payload,
                principal.role,
                relationship,
                secret=get_settings().jwt_secret,
            )
            payload = result.payload
            return "allow", result.redacted_fields, ToolResponse[dict[str, Any]].success(payload)
        return "allow", [], ToolResponse[dict[str, Any]].success(payload)
    except RowAccessDenied as exc:
        return "deny_policy", [], failure(ErrorCode.AUTHZ_DENIED, str(exc), span_id)
    except PolicyViolation as exc:
        return (
            "deny_policy",
            [],
            failure(
                ErrorCode.POLICY_VIOLATION,
                str(exc),
                span_id,
                remediation="adjust the request to satisfy the named policy rule",
            ),
        )
    except DomainNotFound as exc:
        return "allow", [], failure(ErrorCode.NOT_FOUND, str(exc), span_id)
    except DomainValidationError as exc:
        return "allow", [], failure(ErrorCode.VALIDATION_ERROR, str(exc), span_id)
    except Exception:  # anything else is masked as a static internal error
        return "error", [], failure(ErrorCode.INTERNAL_ERROR, "internal error", span_id)
