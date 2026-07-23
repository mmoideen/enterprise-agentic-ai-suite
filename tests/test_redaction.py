"""Redaction policy and relationship resolution (PRD §3.3)."""

import copy
import re
from collections.abc import Callable
from typing import Any

import pytest

from core.identity import Role
from core.policy import redaction
from core.policy.redaction import RedactionResult
from core.policy.relationships import resolve_relationship

SECRET = "unit-test-secret"
ADDRESS = "742 Evergreen Terrace, Springfield"
BAND = {"min": 165000, "mid": 195000, "max": 225000}
FULL_COMPENSATION = {
    "base_salary": 180000,
    "bonus_target_pct": 0.15,
    "equity_annual": 40000,
    "grade_id": "SWE-IC5",
}
ALL_SENSITIVE_SORTED = [
    "compensation.base_salary",
    "compensation.bonus_target_pct",
    "compensation.equity_annual",
    "home_address",
    "ssn",
]
TOKEN_RE = re.compile(r"^tok_ssn_[0-9a-f]{16}-3456$")


def make_payload() -> dict[str, Any]:
    return {
        "worker_id": "EMP-1002",
        "legal_name": "Avery Chen",
        "ssn": "000-12-3456",
        "home_address": ADDRESS,
        "compensation": dict(FULL_COMPENSATION),
        "band": dict(BAND),
    }


def apply_to_sample(role: Role, relationship: str, secret: str = SECRET) -> RedactionResult:
    return redaction.apply(
        "compensation_profile", make_payload(), role, relationship, secret=secret
    )


def check_self_view(result: RedactionResult) -> None:
    assert result.payload["ssn"] == "***-**-3456"
    assert result.payload["home_address"] == ADDRESS
    assert result.payload["compensation"] == FULL_COMPENSATION
    assert result.redacted_fields == ["ssn"]


def check_manager_report_view(result: RedactionResult) -> None:
    assert "ssn" not in result.payload
    assert "home_address" not in result.payload
    assert result.payload["compensation"] == FULL_COMPENSATION
    assert result.redacted_fields == ["home_address", "ssn"]


def check_hr_view(result: RedactionResult) -> None:
    assert TOKEN_RE.fullmatch(result.payload["ssn"])
    assert result.payload["home_address"] == ADDRESS
    assert result.payload["compensation"] == FULL_COMPENSATION
    assert result.redacted_fields == ["ssn"]


def check_most_restrictive(result: RedactionResult) -> None:
    assert "ssn" not in result.payload
    assert "home_address" not in result.payload
    comp = result.payload["compensation"]
    assert comp["base_salary"] is None
    assert "bonus_target_pct" not in comp
    assert "equity_annual" not in comp
    assert comp["grade_id"] == "SWE-IC5"
    assert result.redacted_fields == ALL_SENSITIVE_SORTED


CHECKS: dict[str, Callable[[RedactionResult], None]] = {
    "self_view": check_self_view,
    "manager_report": check_manager_report_view,
    "hr_view": check_hr_view,
    "most_restrictive": check_most_restrictive,
}

BEHAVIOR_TABLE: list[tuple[Role, str, str]] = [
    # any role -> self: mask own ssn, everything else visible.
    *[(role, "self", "self_view") for role in Role],
    (Role.manager, "report", "manager_report"),
    (Role.manager, "other", "most_restrictive"),
    (Role.hr_partner, "report", "hr_view"),
    (Role.hr_partner, "other", "hr_view"),
    (Role.finance_analyst, "report", "most_restrictive"),
    (Role.finance_analyst, "other", "most_restrictive"),
    (Role.cxo, "report", "most_restrictive"),
    (Role.cxo, "other", "most_restrictive"),
    # No explicit rule for employee -> report/other (row-level denial upstream):
    # redaction must still fail safe.
    (Role.employee, "report", "most_restrictive"),
    (Role.employee, "other", "most_restrictive"),
]


@pytest.mark.parametrize(("role", "relationship", "expected_shape"), BEHAVIOR_TABLE)
def test_behavior_table(role: Role, relationship: str, expected_shape: str) -> None:
    result = apply_to_sample(role, relationship)
    CHECKS[expected_shape](result)
    # Band fields survive every combination and are never recorded as redacted.
    assert result.payload["band"] == BAND
    assert not any(path.startswith("band") for path in result.redacted_fields)
    assert result.redacted_fields == sorted(result.redacted_fields)


def test_unknown_relationship_fails_safe() -> None:
    check_most_restrictive(apply_to_sample(Role.manager, "stranger"))


def test_tokenize_deterministic_per_secret() -> None:
    first = apply_to_sample(Role.hr_partner, "other").payload["ssn"]
    second = apply_to_sample(Role.hr_partner, "other").payload["ssn"]
    other_secret = apply_to_sample(Role.hr_partner, "other", secret="another-secret").payload["ssn"]
    assert first == second
    assert first != other_secret
    assert TOKEN_RE.fullmatch(other_secret)


def test_input_payload_not_mutated() -> None:
    payload = make_payload()
    snapshot = copy.deepcopy(payload)
    redaction.apply("compensation_profile", payload, Role.manager, "other", secret=SECRET)
    assert payload == snapshot


def test_unknown_resource_raises() -> None:
    with pytest.raises(ValueError, match="unknown redaction resource"):
        redaction.apply("expense_report", make_payload(), Role.employee, "self", secret=SECRET)


def test_missing_paths_skipped_silently() -> None:
    sparse: dict[str, Any] = {"worker_id": "EMP-1", "compensation": {"base_salary": 100}}
    result = redaction.apply("compensation_profile", sparse, Role.cxo, "other", secret=SECRET)
    assert result.redacted_fields == ["compensation.base_salary"]
    assert result.payload == {"worker_id": "EMP-1", "compensation": {"base_salary": None}}


def test_non_dict_intermediate_node_fails_loudly() -> None:
    # A list where a dict is expected must raise, never silently skip the
    # sensitive fields underneath it.
    payload: dict[str, Any] = {
        "worker_id": "EMP-1",
        "compensation": [{"base_salary": 100}, {"base_salary": 200}],
    }
    with pytest.raises(ValueError, match="non-dict payload node at 'compensation'"):
        redaction.apply("compensation_profile", payload, Role.cxo, "other", secret=SECRET)


class FakeStore:
    """Dict-backed SupervisoryStore: worker_id -> manager_id (None = top of chain)."""

    def __init__(self, managers: dict[str, str | None]) -> None:
        self._managers = managers

    def manager_id_of(self, worker_id: str) -> str | None:
        return self._managers.get(worker_id)


CHAIN = FakeStore({"EMP-3": "EMP-2", "EMP-2": "EMP-1", "EMP-1": None})


def test_relationship_self() -> None:
    assert resolve_relationship(CHAIN, "EMP-3", "EMP-3") == "self"


def test_relationship_direct_report() -> None:
    assert resolve_relationship(CHAIN, "EMP-2", "EMP-3") == "report"


def test_relationship_skip_level_report() -> None:
    assert resolve_relationship(CHAIN, "EMP-1", "EMP-3") == "report"


def test_relationship_other() -> None:
    # Looking up the chain (at your own manager) is "other", not "report".
    assert resolve_relationship(CHAIN, "EMP-3", "EMP-2") == "other"
    assert resolve_relationship(CHAIN, "EMP-2", "EMP-9") == "other"


def test_relationship_cycle_guard_terminates() -> None:
    cyclic = FakeStore({"EMP-A": "EMP-B", "EMP-B": "EMP-A"})
    assert resolve_relationship(cyclic, "EMP-Z", "EMP-A") == "other"
    assert resolve_relationship(cyclic, "EMP-B", "EMP-A") == "report"
