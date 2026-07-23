"""Happy paths for all five governed tools through a real in-memory MCP session."""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession
from mcp.shared.memory import create_connected_server_and_client_session

from core.identity import Role
from core.tokens.issuer import mint, verify
from mcp_server.middleware.audit import set_audit_writer
from mcp_server.middleware.auth import set_principal
from mcp_server.server import mcp
from mcp_server.tools.headcount import set_ledger_path
from telemetry.writer import TelemetryWriter

REPORT_ID_RE = re.compile(r"^exp_[0-9a-f]{12}$")
LEDGER_ID_RE = re.compile(r"^led_[0-9a-f]{12}$")


@pytest.fixture(autouse=True)
def audit_file(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "telemetry-server.jsonl"
    set_audit_writer(TelemetryWriter(path))
    yield path
    set_audit_writer(None)


@pytest.fixture(autouse=True)
def ledger_file(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "ledger.jsonl"
    set_ledger_path(path)
    yield path
    set_ledger_path(None)


@pytest.fixture(autouse=True)
def reset_principal() -> Iterator[None]:
    yield
    set_principal(None)


def login(role: Role, sub: str) -> None:
    """Authenticate the ambient principal exactly as the transports would."""
    set_principal(verify(mint(role, sub)))


async def call(session: ClientSession, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    result = await session.call_tool(tool, args)
    assert not result.isError
    assert result.structuredContent is not None
    return result.structuredContent


async def test_get_employee_compensation_self_view() -> None:
    login(Role.employee, "EMP-1002")
    async with create_connected_server_and_client_session(mcp) as session:
        envelope = await call(session, "get_employee_compensation", {"employee_id": "EMP-1002"})
    assert envelope["ok"] is True
    assert envelope["error"] is None
    data = envelope["data"]
    assert data["worker_id"] == "EMP-1002"
    assert data["ssn"] == "***-**-5259"
    assert data["compensation"]["base_salary"] == "115000"
    assert data["compensation"]["bonus_target_pct"] == 0.1
    assert data["band"] == {"min": "105000", "mid": "120000", "max": "135000"}


async def test_get_compensation_grade() -> None:
    login(Role.finance_analyst, "EMP-1003")
    async with create_connected_server_and_client_session(mcp) as session:
        envelope = await call(
            session,
            "get_compensation_grade",
            {"job_profile": "Staff Software Engineer", "management_level": "IC5"},
        )
    assert envelope["ok"] is True
    data = envelope["data"]
    assert data["grade_id"] == "SWE-IC5"
    assert data["job_profile_family"] == "Software Engineering"
    assert data["band_min"] == "165000"
    assert data["band_max"] == "225000"


async def test_submit_expense_report() -> None:
    login(Role.employee, "EMP-1002")
    async with create_connected_server_and_client_session(mcp) as session:
        envelope = await call(
            session,
            "submit_expense_report",
            {
                "employee_id": "EMP-1002",
                "line_items": [
                    {"category": "travel", "amount": 120.5, "description": "hotel receipt"},
                    {"category": "meals", "amount": 40, "description": "team lunch receipt"},
                ],
                "total_amount": 160.5,
            },
        )
    assert envelope["ok"] is True
    data = envelope["data"]
    assert REPORT_ID_RE.match(data["report_id"])
    assert data["status"] == "submitted"
    assert data["total_amount"] == "160.5"


async def test_query_financial_variance() -> None:
    login(Role.finance_analyst, "EMP-1003")
    async with create_connected_server_and_client_session(mcp) as session:
        envelope = await call(
            session,
            "query_financial_variance",
            {"department_id": "CC-6100", "fiscal_quarter": "FY26-Q3"},
        )
    assert envelope["ok"] is True
    data = envelope["data"]
    assert data["cost_center_id"] == "CC-6100"
    assert data["fiscal_quarter"] == "FY26-Q3"
    assert data["budget"] == "326000"
    assert data["actuals"] == "156000"
    assert data["committed"] == "48000"
    assert data["remaining"] == "122000"
    assert data["variance_pct"] == "-37.4"
    assert data["headcount_budget"] == 3
    assert data["headcount_actual"] == 3


async def test_commit_headcount_request_idempotent(ledger_file: Path) -> None:
    login(Role.cxo, "EMP-1001")
    request = {
        "position_request_id": "PR-2026-001",
        "job_profile": "Staff Software Engineer",
        "management_level": "IC5",
        "cost_center_id": "CC-4100",
        "fiscal_quarter": "FY26-Q3",
        "target_comp": 190000,
        "justification": "backfill approved in Q3 plan",
        "approved_by": "EMP-1001",
    }
    async with create_connected_server_and_client_session(mcp) as session:
        first = await call(session, "commit_headcount_request", {"request": request})
        second = await call(session, "commit_headcount_request", {"request": request})

    assert first["ok"] is True and second["ok"] is True
    assert LEDGER_ID_RE.match(first["data"]["ledger_id"])
    assert second["data"] == first["data"]
    assert first["data"]["position_request_id"] == "PR-2026-001"
    lines = [line for line in ledger_file.read_text().splitlines() if line.strip()]
    assert len(lines) == 1


async def test_commit_headcount_request_distinct_keys_append_distinct_rows(
    ledger_file: Path,
) -> None:
    """``position_request_id`` IS the idempotency key: a different id is a new commit."""
    login(Role.cxo, "EMP-1001")
    base = {
        "job_profile": "Staff Software Engineer",
        "management_level": "IC5",
        "cost_center_id": "CC-4100",
        "fiscal_quarter": "FY26-Q3",
        "target_comp": 190000,
        "justification": "backfill approved in Q3 plan",
        "approved_by": "EMP-1001",
    }
    async with create_connected_server_and_client_session(mcp) as session:
        first = await call(
            session,
            "commit_headcount_request",
            {"request": {**base, "position_request_id": "PR-2026-001"}},
        )
        second = await call(
            session,
            "commit_headcount_request",
            {"request": {**base, "position_request_id": "PR-2026-002"}},
        )

    assert first["ok"] is True and second["ok"] is True
    assert first["data"]["position_request_id"] == "PR-2026-001"
    assert second["data"]["position_request_id"] == "PR-2026-002"
    assert first["data"]["ledger_id"] != second["data"]["ledger_id"]
    lines = [line for line in ledger_file.read_text().splitlines() if line.strip()]
    assert len(lines) == 2
