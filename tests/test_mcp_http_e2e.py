"""Offline end-to-end proof: real uvicorn + real streamable-HTTP MCP clients.

Two clients with different role JWTs hit the SAME server process; each sees a
different redaction of the same worker — per-caller zero trust on one server.
Trace ids supplied via ``X-Trace-Id`` must land on the audited tool spans, and
a supplied ``X-Span-Id`` becomes those spans' ``parent_span_id``.
"""

import re
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from core.identity import Role
from core.tokens.issuer import mint
from mcp_server.middleware.audit import set_audit_writer
from mcp_server.server import build_http_app
from telemetry.events import ToolSpanEvent, event_from_json_line
from telemetry.writer import TelemetryWriter

SSN_TOKEN_RE = re.compile(r"^tok_ssn_[0-9a-f]{16}-\d{4}$")
HR_TRACE_ID = "aaaa1111bbbb2222cccc3333dddd4444"
FIN_TRACE_ID = "eeee5555ffff6666aaaa7777bbbb8888"
HR_SPAN_ID = "abcd1234abcd1234"


@pytest.fixture(autouse=True)
def audit_file(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "telemetry-server.jsonl"
    set_audit_writer(TelemetryWriter(path))
    yield path
    set_audit_writer(None)


@pytest.fixture
def http_server() -> Iterator[str]:
    """Boot uvicorn with the governed app on an ephemeral port in a thread."""
    config = uvicorn.Config(
        build_http_app(), host="127.0.0.1", port=0, log_level="warning", lifespan="on"
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("uvicorn did not start within 10s")
        time.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join(timeout=10)


def read_spans(path: Path) -> list[ToolSpanEvent]:
    if not path.exists():
        return []
    events = [event_from_json_line(line) for line in path.read_text().splitlines() if line.strip()]
    return [event for event in events if isinstance(event, ToolSpanEvent)]


def all_keys(node: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            keys.add(key)
            keys |= all_keys(value)
    elif isinstance(node, list):
        for item in node:
            keys |= all_keys(item)
    return keys


async def _call_compensation(
    url: str, token: str, trace_id: str, span_id: str | None = None
) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {token}", "X-Trace-Id": trace_id}
    if span_id is not None:
        headers["X-Span-Id"] = span_id
    http_client = httpx.AsyncClient(
        headers=headers, timeout=httpx.Timeout(10), follow_redirects=True
    )
    async with (
        streamable_http_client(url, http_client=http_client) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        tools = await session.list_tools()
        assert len(tools.tools) == 5
        result = await session.call_tool("get_employee_compensation", {"employee_id": "EMP-1004"})
    assert not result.isError
    assert result.structuredContent is not None
    return result.structuredContent


async def test_per_caller_redaction_on_one_server(http_server: str, audit_file: Path) -> None:
    hr_envelope = await _call_compensation(
        http_server, mint(Role.hr_partner, "EMP-1002"), HR_TRACE_ID, span_id=HR_SPAN_ID
    )
    assert hr_envelope["ok"] is True
    hr_data = hr_envelope["data"]
    assert SSN_TOKEN_RE.match(hr_data["ssn"]), "hr_partner must see a tokenized ssn"
    assert hr_data["home_address"]

    fin_envelope = await _call_compensation(
        http_server, mint(Role.finance_analyst, "EMP-1003"), FIN_TRACE_ID
    )
    assert fin_envelope["ok"] is True
    fin_keys = all_keys(fin_envelope["data"])
    assert "ssn" not in fin_keys, "finance_analyst must not receive an ssn key at all"
    assert "home_address" not in fin_keys
    assert fin_envelope["data"]["compensation"]["base_salary"] is None
    assert fin_envelope["data"]["band"]["min"] is not None

    spans = [s for s in read_spans(audit_file) if s.tool_name == "get_employee_compensation"]
    hr_spans = [s for s in spans if s.trace_id == HR_TRACE_ID]
    fin_spans = [s for s in spans if s.trace_id == FIN_TRACE_ID]
    assert len(hr_spans) == 1 and len(fin_spans) == 1
    assert hr_spans[0].caller_role == "hr_partner"
    assert hr_spans[0].authz_decision == "allow"
    assert fin_spans[0].caller_role == "finance_analyst"
    assert fin_spans[0].authz_decision == "allow"
    assert fin_spans[0].transport == "streamable_http"
    # X-Span-Id parents the audited tool span; a client without it gets None.
    assert hr_spans[0].parent_span_id == HR_SPAN_ID
    assert fin_spans[0].parent_span_id is None
