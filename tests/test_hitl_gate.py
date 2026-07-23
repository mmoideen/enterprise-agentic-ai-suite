"""HITL gate tests: approval artifact persistence and the commit guard."""

import json
from datetime import UTC, datetime
from pathlib import Path

from orchestrator.hitl.gate import (
    approval_path,
    commit_allowed,
    load_decision,
    make_commit_guard,
    save_decision,
)
from orchestrator.protocols.a2a_schema import ApprovalDecision


def _decision(approved: bool, rationale: str) -> ApprovalDecision:
    return ApprovalDecision(
        approved=approved,
        approver_sub="EMP-1001",
        approver_role="cxo",
        rationale=rationale,
        ts=datetime(2026, 7, 23, 14, 10, 0, tzinfo=UTC),
    )


def test_commit_allowed_without_decision(tmp_path: Path) -> None:
    assert commit_allowed(tmp_path) == (False, "no approval recorded")


def test_commit_allowed_denied(tmp_path: Path) -> None:
    save_decision(tmp_path, _decision(approved=False, rationale="too costly"))
    assert commit_allowed(tmp_path) == (False, "denied by EMP-1001: too costly")


def test_commit_allowed_approved(tmp_path: Path) -> None:
    save_decision(tmp_path, _decision(approved=True, rationale="fits budget"))
    assert commit_allowed(tmp_path) == (True, "approved by EMP-1001")


def test_commit_allowed_fails_closed_on_garbage_record(tmp_path: Path) -> None:
    approval_path(tmp_path).write_text('{"approved": "maybe"}', encoding="utf-8")
    allowed, reason = commit_allowed(tmp_path)
    assert allowed is False
    assert reason == "approval record invalid"


def test_guard_passes_non_commit_tools_without_approval(tmp_path: Path) -> None:
    guard = make_commit_guard(tmp_path)
    assert guard("get_employee_compensation") == (True, "not a commit tool")
    assert guard("query_financial_variance") == (True, "not a commit tool")


def test_guard_blocks_commit_tools_without_approval(tmp_path: Path) -> None:
    guard = make_commit_guard(tmp_path)
    assert guard("commit_headcount_request") == (False, "no approval recorded")
    assert guard("mcp__hcm__commit_headcount_request") == (False, "no approval recorded")


def test_guard_blocks_commit_after_denial(tmp_path: Path) -> None:
    save_decision(tmp_path, _decision(approved=False, rationale="freeze"))
    guard = make_commit_guard(tmp_path)
    assert guard("commit_headcount_request") == (False, "denied by EMP-1001: freeze")


def test_guard_rereads_disk_on_every_call(tmp_path: Path) -> None:
    guard = make_commit_guard(tmp_path)
    assert guard("commit_headcount_request")[0] is False
    save_decision(tmp_path, _decision(approved=True, rationale="go"))
    assert guard("commit_headcount_request") == (True, "approved by EMP-1001")


def test_save_decision_is_atomic_and_valid_json(tmp_path: Path) -> None:
    path = save_decision(tmp_path, _decision(approved=True, rationale="go"))
    assert path == approval_path(tmp_path)
    assert path.exists()
    assert not path.with_suffix(path.suffix + ".tmp").exists()
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["approved"] is True
    restored = ApprovalDecision.model_validate(payload)
    assert restored.approver_sub == "EMP-1001"


def test_save_decision_overwrites_previous_decision(tmp_path: Path) -> None:
    save_decision(tmp_path, _decision(approved=False, rationale="first pass"))
    save_decision(tmp_path, _decision(approved=True, rationale="second pass"))
    decision = load_decision(tmp_path)
    assert decision is not None
    assert decision.approved is True
    assert decision.rationale == "second pass"


def test_load_decision_absent_returns_none(tmp_path: Path) -> None:
    assert load_decision(tmp_path) is None
