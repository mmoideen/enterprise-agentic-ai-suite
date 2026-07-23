"""Scope-matrix invariants (PRD §3.2)."""

from datetime import UTC, datetime, timedelta

import pytest

from core.identity import SCOPE_MATRIX, Principal, Role, missing_scopes


def _holders(scope: str) -> set[Role]:
    return {role for role, scopes in SCOPE_MATRIX.items() if scope in scopes}


def test_matrix_covers_every_role() -> None:
    assert set(SCOPE_MATRIX) == set(Role)


@pytest.mark.parametrize("role", list(Role))
def test_every_role_holds_baseline_scopes(role: Role) -> None:
    assert {"comp.read.self", "expense.submit.self"} <= SCOPE_MATRIX[role]


def test_only_cxo_holds_headcount_commit() -> None:
    assert _holders("headcount.commit") == {Role.cxo}


def test_only_hr_partner_holds_read_all_and_pii() -> None:
    assert _holders("comp.read.all") == {Role.hr_partner}
    assert _holders("comp.pii.read") == {Role.hr_partner}


def test_only_finance_analyst_and_cxo_hold_variance() -> None:
    assert _holders("variance.read.all") == {Role.finance_analyst, Role.cxo}


def test_only_manager_holds_team_read() -> None:
    assert _holders("comp.read.team") == {Role.manager}


def test_missing_scopes_reports_exact_gap() -> None:
    principal = Principal(
        sub="EMP-1002",
        role=Role.employee,
        scopes=SCOPE_MATRIX[Role.employee],
        token_id="a" * 32,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        transport="streamable_http",
    )
    assert missing_scopes(principal, frozenset({"comp.read.self"})) == frozenset()
    assert missing_scopes(principal, frozenset({"comp.read.self", "headcount.commit"})) == (
        frozenset({"headcount.commit"})
    )
