"""Pydantic I/O models for the governed MCP tools (PRD §4.2).

``CompensationProfile`` mirrors the exact payload shape the redaction policy
targets (dotted paths ``ssn``, ``home_address``, ``compensation.*``) — the
model is the contract between the domain handlers and ``core.policy.redaction``.

``HeadcountCommitResult`` deliberately mirrors — but does not import — the
orchestrator's ``CommitReceipt``: the server must never depend on orchestrator
code. Money is always ``Decimal``.
"""

from decimal import Decimal

from pydantic import BaseModel, Field

Money = Decimal


class CompensationBand(BaseModel):
    """Salary band bounds for the target's compensation grade."""

    min: Money
    mid: Money
    max: Money


class CompensationDetails(BaseModel):
    """The sensitive compensation figures; every field is a redaction target."""

    base_salary: Money
    bonus_target_pct: float
    equity_annual: Money
    grade_id: str


class CompensationProfile(BaseModel):
    """Full compensation view of one worker, pre-redaction."""

    worker_id: str
    legal_name: str
    ssn: str
    home_address: str
    compensation: CompensationDetails
    band: CompensationBand


class GradeInfo(BaseModel):
    """Aggregate band data for one (job profile family, management level)."""

    grade_id: str
    job_profile_family: str
    management_level: str
    band_min: Money
    band_mid: Money
    band_max: Money


class ExpenseLineItem(BaseModel):
    """One line of an expense report."""

    category: str = Field(min_length=1)
    amount: Money = Field(gt=0)
    description: str = ""


class ExpenseResult(BaseModel):
    """Outcome of a successfully submitted expense report."""

    report_id: str
    status: str
    total_amount: Money


class VarianceReport(BaseModel):
    """Budget vs actuals vs committed for one cost center and quarter."""

    cost_center_id: str
    fiscal_quarter: str
    budget: Money
    actuals: Money
    committed: Money
    remaining: Money
    variance_pct: Decimal
    headcount_budget: int
    headcount_actual: int


class HeadcountCommitRequest(BaseModel):
    """A validated request to commit an approved headcount position."""

    position_request_id: str = Field(min_length=1)
    job_profile: str
    management_level: str
    cost_center_id: str
    fiscal_quarter: str
    target_comp: Money
    justification: str
    approved_by: str


class HeadcountCommitResult(BaseModel):
    """Ledger receipt for a committed headcount request.

    Mirrors the orchestrator's ``CommitReceipt`` shape without importing it.
    """

    ledger_id: str
    position_request_id: str
    committed_at: str
