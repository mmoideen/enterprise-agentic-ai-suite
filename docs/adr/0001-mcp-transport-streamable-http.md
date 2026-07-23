# ADR-0001 — Streamable HTTP as the primary MCP transport, with hand-rolled ASGI auth

**Status:** accepted (2026-07-23)

## Context

The core zero-trust demo requires **multiple concurrently authenticated identities
against one server**: three specialist agents holding three different role JWTs, each
call authorized and redacted per caller (PRD §4.5). MCP offers two transports with very
different identity properties:

- **stdio** — one process per client; any identity decision is made once, at process
  startup. Per-request identity is impossible by construction.
- **streamable HTTP** — every request carries its own headers, so a bearer token can
  ride `Authorization` per call.

Separately, a transport-auth mechanism was needed. The MCP Python SDK ships an auth
integration for HTTP servers (a `TokenVerifier` protocol wired via FastMCP's auth
settings), designed around OAuth 2.1 resource-server semantics — protected-resource
metadata, issuer/authorization-server discovery, scopes declared in server settings.

## Decision

1. **Streamable HTTP is the primary transport** (`stateless_http=True`). stdio is kept
   as a secondary mode for MCP Inspector / desktop clients, explicitly documented as
   weaker: the process verifies `MCP_DEV_TOKEN` once at startup and pins that single
   principal for its lifetime (`server.run_stdio`).
2. **Authentication is a purpose-built, pure-ASGI middleware**
   (`src/mcp_server/middleware/auth.py`) wrapped around FastMCP's
   `streamable_http_app()` — not the SDK's `TokenVerifier` integration. It verifies the
   bearer JWT on every request except `/healthz`, publishes the verified `Principal`
   through a `ContextVar` set *before* the downstream app runs (tool-execution tasks
   spawned by the MCP session manager inherit it, because task context is copied at
   spawn), binds the request's `X-Trace-Id` (when syntactically valid) for
   cross-module trace joins, and rejects with `401` + `WWW-Authenticate: Bearer` and a
   reason-category-only body.

## Why hand-rolled instead of the SDK's TokenVerifier

- **The auth path is the exhibit.** This repository exists to show governance
  engineering. `auth.py` is 110 lines of visible, self-contained, directly testable
  security code — JWT verification, principal publication, trace binding, 401 shape —
  rather than behavior delegated into SDK plumbing a reviewer would have to
  reverse-engineer.
- **The SDK integration models OAuth 2.1; this demo is not OAuth.** Tokens here come
  from a dev issuer (`suite mint-token`, HS256, shared local secret) with no
  authorization server, no discovery metadata, no token endpoint. Wrapping OAuth-shaped
  machinery around a non-OAuth dev issuer would misrepresent what the demo is —
  the PRD treats naming things honestly as a feature (PRD Appendix A).
- **Auditing unauthenticated attempts.** The middleware emits a `tool_span` with
  `authz_decision="unauthenticated"` for every rejected request (`tool_name:
  "transport_auth"`), keeping denials-before-authentication inside the same audit
  stream as everything else. That hook point belongs to the middleware.

## Consequences

- One server process serves many identities; the per-caller redaction proof over real
  HTTP (`tests/test_mcp_http_e2e.py`) is possible at all.
- We own security-critical code, so it is tested like it: missing / garbage / expired /
  tampered tokens each produce a 401 with a category-only body
  (`tests/test_http_auth.py`), and wrong-audience / wrong-issuer / clamped-scope cases
  are covered at the verifier (`tests/test_token_issuer.py`).
- The 401 body never echoes the token, its claims, or internals — asserted in tests.
- This is transport authentication for a local showcase, not a production identity
  architecture: HS256 with a shared dev secret, no key rotation, no revocation. The
  README and PRD say so plainly.
- stdio mode loses per-request identity; it is documented as the weaker mode and used
  only for inspector-style tooling.

## Alternatives considered

- **SDK `TokenVerifier` + FastMCP auth settings** — rejected for the reasons above:
  wrong protocol shape for a dev-JWT demo, and it hides the showcase's most important
  code path.
- **stdio-only transport** — rejected: one pinned identity per process makes the
  multi-identity zero-trust demo impossible; three agents would need three servers and
  the "same server, different views" proof disappears.
- **Session-scoped auth (authenticate once at `initialize`)** — rejected: identity
  must be per *request*, not per session, to keep the server stateless
  (`stateless_http=True`) and to make every call independently attributable in the
  audit trail.
