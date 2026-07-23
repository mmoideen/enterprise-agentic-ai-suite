"""Roles, the role-to-scope matrix, and the authenticated Principal (PRD §3.2).

The scope matrix is the single source of truth for what each role may do.
Token verification always intersects a token's claimed scopes with its
role's row here, so a token can never exceed its role.
"""

from enum import StrEnum
from typing import Literal

from pydantic import AwareDatetime, BaseModel


class Role(StrEnum):
    """The five demo personas; all authorization derives from this role."""

    employee = "employee"
    manager = "manager"
    hr_partner = "hr_partner"
    finance_analyst = "finance_analyst"
    cxo = "cxo"


SCOPE_MATRIX: dict[Role, frozenset[str]] = {
    Role.employee: frozenset({"comp.read.self", "expense.submit.self"}),
    Role.manager: frozenset({"comp.read.self", "comp.read.team", "expense.submit.self"}),
    Role.hr_partner: frozenset(
        {
            "comp.read.self",
            "comp.read.all",
            "comp.read.aggregate",
            "comp.pii.read",
            "expense.submit.self",
        }
    ),
    Role.finance_analyst: frozenset(
        {"comp.read.self", "comp.read.aggregate", "expense.submit.self", "variance.read.all"}
    ),
    Role.cxo: frozenset(
        {
            "comp.read.self",
            "comp.read.aggregate",
            "expense.submit.self",
            "variance.read.all",
            "headcount.commit",
        }
    ),
}
"""Role -> granted scopes (PRD §3.2). Claimed token scopes are clamped to this row."""


class Principal(BaseModel):
    """An authenticated caller. Produced only by successful token verification."""

    sub: str
    role: Role
    scopes: frozenset[str]
    token_id: str
    expires_at: AwareDatetime
    transport: Literal["streamable_http", "stdio"]


def missing_scopes(principal: Principal, required: frozenset[str]) -> frozenset[str]:
    """Return the scopes in *required* that *principal* lacks (empty == authorized)."""
    return required - principal.scopes
