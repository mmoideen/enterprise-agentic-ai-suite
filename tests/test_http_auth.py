"""Transport authentication: 401 semantics, safe bodies, and the audit trail."""

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from mcp.types import LATEST_PROTOCOL_VERSION

from core.identity import Role
from core.tokens.issuer import mint
from mcp_server.middleware.audit import set_audit_writer
from mcp_server.server import build_http_app, create_server
from telemetry.events import ToolSpanEvent, event_from_json_line
from telemetry.writer import TelemetryWriter

BASE_URL = "http://127.0.0.1:8765"
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}
INITIALIZE_BODY = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": LATEST_PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "auth-test", "version": "0.0.0"},
    },
}
LEAK_MARKERS = ("/Users", "Traceback", ".py", "fixtures")


@pytest.fixture(autouse=True)
def audit_file(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "telemetry-server.jsonl"
    set_audit_writer(TelemetryWriter(path))
    yield path
    set_audit_writer(None)


def read_spans(path: Path) -> list[ToolSpanEvent]:
    if not path.exists():
        return []
    events = [event_from_json_line(line) for line in path.read_text().splitlines() if line.strip()]
    return [event for event in events if isinstance(event, ToolSpanEvent)]


def client_for(app: object) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
    return httpx.AsyncClient(transport=transport, base_url=BASE_URL)


async def test_healthz_requires_no_auth() -> None:
    async with client_for(build_http_app()) as client:
        response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_missing_token_is_401_and_audited(audit_file: Path) -> None:
    async with client_for(build_http_app()) as client:
        response = await client.post("/mcp", json=INITIALIZE_BODY, headers=MCP_HEADERS)

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == {"error": "unauthorized", "detail": "missing_token"}
    for marker in LEAK_MARKERS:
        assert marker not in response.text

    spans = read_spans(audit_file)
    assert len(spans) == 1
    span = spans[0]
    assert span.tool_name == "transport_auth"
    assert span.authz_decision == "unauthenticated"
    assert span.caller_sub == "anonymous"
    assert span.caller_role == "anonymous"
    assert span.error_code == "AUTHZ_DENIED"


async def test_garbage_token_is_401_with_reason_category_only() -> None:
    headers = {**MCP_HEADERS, "Authorization": "Bearer not-a-real-jwt"}
    async with client_for(build_http_app()) as client:
        response = await client.post("/mcp", json=INITIALIZE_BODY, headers=headers)

    assert response.status_code == 401
    body = response.json()
    assert body["error"] == "unauthorized"
    assert body["detail"] == "malformed"
    assert "not-a-real-jwt" not in response.text


async def test_expired_token_is_401() -> None:
    expired = mint(Role.hr_partner, "EMP-1002", ttl_seconds=-120)
    headers = {**MCP_HEADERS, "Authorization": f"Bearer {expired}"}
    async with client_for(build_http_app()) as client:
        response = await client.post("/mcp", json=INITIALIZE_BODY, headers=headers)

    assert response.status_code == 401
    assert response.json()["detail"] == "expired"
    assert expired not in response.text


async def test_tampered_token_is_401() -> None:
    token = mint(Role.hr_partner, "EMP-1002")
    tampered = token[:-4] + ("aaaa" if not token.endswith("aaaa") else "bbbb")
    headers = {**MCP_HEADERS, "Authorization": f"Bearer {tampered}"}
    async with client_for(build_http_app()) as client:
        response = await client.post("/mcp", json=INITIALIZE_BODY, headers=headers)

    assert response.status_code == 401
    assert response.json()["detail"] in {"invalid_signature", "malformed"}


async def test_valid_token_is_not_401() -> None:
    server = create_server()
    app = build_http_app(server)
    headers = {**MCP_HEADERS, "Authorization": f"Bearer {mint(Role.hr_partner, 'EMP-1002')}"}
    async with server.session_manager.run(), client_for(app) as client:
        response = await client.post("/mcp", json=INITIALIZE_BODY, headers=headers)

    assert response.status_code != 401
    assert response.status_code == 200
