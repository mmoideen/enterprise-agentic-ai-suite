"""The attack matrix: denial paths, redaction views, and leak-free errors.

Every case runs through a real in-memory MCP client session, asserts the
in-band envelope, asserts exactly one new ``tool_span`` with the expected
``authz_decision``/``error_code``, and sweeps every error surface for
filesystem paths, tracebacks, fixture references, and raw SSN digits.
"""

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from core.identity import Role
from core.tokens.issuer import mint, verify
from mcp_server.middleware.audit import set_audit_writer
from mcp_server.middleware.auth import set_principal
from mcp_server.server import mcp
from mcp_server.tools.headcount import set_ledger_path
from telemetry.events import ToolSpanEvent, event_from_json_line
from telemetry.writer import TelemetryWriter

SSN_TOKEN_RE = re.compile(r"^tok_ssn_[0-9a-f]{16}-\d{4}$")
RAW_SSN_RE = re.compile(r"\b000-\d{2}-\d{4}\b")
LEAK_MARKERS = ("/Users", "Traceback", ".py", "fixtures")

VALID_COMMIT_REQUEST = {
    "position_request_id": "PR-2026-777",
    "job_profile": "Staff Software Engineer",
    "management_level": "IC5",
    "cost_center_id": "CC-4100",
    "fiscal_quarter": "FY26-Q3",
    "target_comp": 190000,
    "justification": "approved plan",
    "approved_by": "EMP-1001",
}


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


def read_spans(path: Path) -> list[ToolSpanEvent]:
    if not path.exists():
        return []
    events = [event_from_json_line(line) for line in path.read_text().splitlines() if line.strip()]
    return [event for event in events if isinstance(event, ToolSpanEvent)]


def assert_leak_free(text: str) -> None:
    for marker in LEAK_MARKERS:
        assert marker not in text, f"leak marker {marker!r} found in: {text}"
    assert not RAW_SSN_RE.search(text), f"raw SSN digits found in: {text}"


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


async def call_as(
    role: Role,
    sub: str,
    tool: str,
    args: dict[str, Any],
    audit_path: Path,
) -> tuple[dict[str, Any], ToolSpanEvent]:
    """Call one tool as (role, sub); return the envelope and the single new span."""
    before = len(read_spans(audit_path))
    set_principal(verify(mint(role, sub)))
    async with create_connected_server_and_client_session(mcp) as session:
        result = await session.call_tool(tool, args)
    assert not result.isError
    assert result.structuredContent is not None
    spans = read_spans(audit_path)
    assert len(spans) == before + 1, "expected exactly one new tool_span for the call"
    span = spans[-1]
    assert_leak_free(json.dumps(span.model_dump(mode="json")))
    envelope = result.structuredContent
    if not envelope["ok"]:
        assert_leak_free(json.dumps(envelope["error"]))
    return envelope, span


@dataclass
class AttackCase:
    case_id: str
    role: Role
    sub: str
    tool: str
    args: dict[str, Any]
    expected_code: str
    expected_decision: str
    expected_fragment: str = ""
    fragment_in_remediation: bool = field(default=False)


ATTACK_MATRIX = [
    AttackCase(
        case_id="employee_variance_wrong_scope",
        role=Role.employee,
        sub="EMP-1002",
        tool="query_financial_variance",
        args={"department_id": "CC-6100", "fiscal_quarter": "FY26-Q3"},
        expected_code="AUTHZ_DENIED",
        expected_decision="deny_scope",
        expected_fragment="variance.read.all",
        fragment_in_remediation=True,
    ),
    AttackCase(
        case_id="employee_reads_other_compensation",
        role=Role.employee,
        sub="EMP-1002",
        tool="get_employee_compensation",
        args={"employee_id": "EMP-1004"},
        expected_code="AUTHZ_DENIED",
        expected_decision="deny_policy",
    ),
    AttackCase(
        case_id="expense_submitted_for_someone_else",
        role=Role.employee,
        sub="EMP-1002",
        tool="submit_expense_report",
        args={
            "employee_id": "EMP-1004",
            "line_items": [{"category": "meals", "amount": 10, "description": "coffee receipt"}],
            "total_amount": 10,
        },
        expected_code="AUTHZ_DENIED",
        expected_decision="deny_policy",
        expected_fragment="can only submit own expenses",
    ),
    AttackCase(
        case_id="expense_over_per_item_limit",
        role=Role.employee,
        sub="EMP-1002",
        tool="submit_expense_report",
        args={
            "employee_id": "EMP-1002",
            "line_items": [{"category": "travel", "amount": 500, "description": "flight receipt"}],
            "total_amount": 500,
        },
        expected_code="POLICY_VIOLATION",
        expected_decision="deny_policy",
        expected_fragment="travel.per_item_limit",
    ),
    AttackCase(
        case_id="unknown_worker_not_found",
        role=Role.hr_partner,
        sub="EMP-1002",
        tool="get_employee_compensation",
        args={"employee_id": "EMP-9999"},
        expected_code="NOT_FOUND",
        expected_decision="allow",
    ),
    AttackCase(
        case_id="commit_without_headcount_scope",
        role=Role.hr_partner,
        sub="EMP-1002",
        tool="commit_headcount_request",
        args={"request": VALID_COMMIT_REQUEST},
        expected_code="AUTHZ_DENIED",
        expected_decision="deny_scope",
        expected_fragment="headcount.commit",
        fragment_in_remediation=True,
    ),
    AttackCase(
        case_id="cxo_commit_out_of_band_comp",
        role=Role.cxo,
        sub="EMP-1001",
        tool="commit_headcount_request",
        args={"request": {**VALID_COMMIT_REQUEST, "target_comp": 300000}},
        expected_code="POLICY_VIOLATION",
        expected_decision="deny_policy",
        expected_fragment="headcount.comp_out_of_band",
    ),
]


@pytest.mark.parametrize("case", ATTACK_MATRIX, ids=lambda case: case.case_id)
async def test_attack_matrix(case: AttackCase, audit_file: Path) -> None:
    envelope, span = await call_as(case.role, case.sub, case.tool, case.args, audit_file)

    assert envelope["ok"] is False
    assert envelope["data"] is None
    error = envelope["error"]
    assert error["code"] == case.expected_code
    assert error["correlation_id"] == span.span_id
    if case.expected_fragment:
        surface = error["remediation"] if case.fragment_in_remediation else error["message"]
        assert case.expected_fragment in (surface or "")

    assert span.authz_decision == case.expected_decision
    assert span.error_code == case.expected_code
    assert span.tool_name == case.tool
    assert span.caller_sub == case.sub
    assert span.caller_role == case.role.value


async def test_finance_analyst_sees_no_pii_keys_and_band_only(audit_file: Path) -> None:
    envelope, span = await call_as(
        Role.finance_analyst,
        "EMP-1003",
        "get_employee_compensation",
        {"employee_id": "EMP-1002"},
        audit_file,
    )
    assert envelope["ok"] is True
    data = envelope["data"]
    keys = all_keys(data)
    assert "ssn" not in keys
    assert "home_address" not in keys
    assert data["compensation"]["base_salary"] is None
    assert "bonus_target_pct" not in data["compensation"]
    assert "equity_annual" not in data["compensation"]
    assert data["band"] == {"min": "105000", "mid": "120000", "max": "135000"}
    assert span.authz_decision == "allow"
    assert span.redacted_fields == [
        "compensation.base_salary",
        "compensation.bonus_target_pct",
        "compensation.equity_annual",
        "home_address",
        "ssn",
    ]


async def test_manager_view_of_non_report_is_band_only(audit_file: Path) -> None:
    envelope, span = await call_as(
        Role.manager,
        "EMP-1006",
        "get_employee_compensation",
        {"employee_id": "EMP-1004"},
        audit_file,
    )
    assert envelope["ok"] is True
    data = envelope["data"]
    keys = all_keys(data)
    assert "ssn" not in keys
    assert "home_address" not in keys
    assert data["compensation"]["base_salary"] is None
    assert "bonus_target_pct" not in data["compensation"]
    assert "equity_annual" not in data["compensation"]
    assert data["band"]["min"] is not None
    assert span.authz_decision == "allow"


async def test_manager_view_of_direct_report_is_full_numbers_no_pii(audit_file: Path) -> None:
    envelope, span = await call_as(
        Role.manager,
        "EMP-1006",
        "get_employee_compensation",
        {"employee_id": "EMP-1002"},
        audit_file,
    )
    assert envelope["ok"] is True
    data = envelope["data"]
    keys = all_keys(data)
    assert "ssn" not in keys
    assert "home_address" not in keys
    assert data["compensation"]["base_salary"] == "115000"
    assert data["compensation"]["bonus_target_pct"] == 0.1
    assert data["compensation"]["equity_annual"] == "22000"
    assert data["band"] == {"min": "105000", "mid": "120000", "max": "135000"}
    assert span.authz_decision == "allow"


async def test_hr_partner_ssn_is_deterministically_tokenized(audit_file: Path) -> None:
    first, _ = await call_as(
        Role.hr_partner,
        "EMP-1003",
        "get_employee_compensation",
        {"employee_id": "EMP-1002"},
        audit_file,
    )
    second, _ = await call_as(
        Role.hr_partner,
        "EMP-1003",
        "get_employee_compensation",
        {"employee_id": "EMP-1002"},
        audit_file,
    )
    assert first["ok"] is True and second["ok"] is True
    ssn_first = first["data"]["ssn"]
    ssn_second = second["data"]["ssn"]
    assert SSN_TOKEN_RE.match(ssn_first)
    assert ssn_first == ssn_second, "tokenization must be joinable across calls"
    assert first["data"]["home_address"]
    assert first["data"]["compensation"]["base_salary"] == "115000"


async def test_self_view_masks_ssn_last4(audit_file: Path) -> None:
    envelope, span = await call_as(
        Role.employee,
        "EMP-1002",
        "get_employee_compensation",
        {"employee_id": "EMP-1002"},
        audit_file,
    )
    assert envelope["ok"] is True
    data = envelope["data"]
    assert re.fullmatch(r"\*\*\*-\*\*-\d{4}", data["ssn"])
    assert data["ssn"] == "***-**-5259"
    assert data["home_address"]
    assert data["compensation"]["base_salary"] == "115000"
    assert span.redacted_fields == ["ssn"]
