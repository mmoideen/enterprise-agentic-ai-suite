"""Pydantic models for the synthetic Workday-shaped HCM/Financials dataset (PRD §3.1).

Every record in this package is synthetic by construction:

- SSNs come exclusively from the SSA-invalid ``000-XX-XXXX`` range.
- Emails live on the reserved ``@example.com`` domain.
- Home addresses are obviously fake (``..., Springfield, ZZ 00000``).

Money is always ``Decimal`` — float arithmetic has no place in compensation
or budget figures. Fixtures store dollar amounts as plain JSON integers;
pydantic coerces them to ``Decimal`` losslessly at load time. Models are
frozen because fixture data is shared read-only state across modules.
"""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator

ManagementLevel = Literal[
    "IC1", "IC2", "IC3", "IC4", "IC5", "IC6", "M3", "M4", "M5", "M6", "E7", "E8"
]
"""Position ladder (PRD §3.1): individual contributor, manager, executive."""

WorkerId = Annotated[str, StringConstraints(pattern=r"^EMP-\d{4}$")]
PositionId = Annotated[str, StringConstraints(pattern=r"^POS-\d{4}$")]
CostCenterId = Annotated[str, StringConstraints(pattern=r"^CC-\d{4}$")]
OrgId = Annotated[str, StringConstraints(pattern=r"^ORG-\d{4}$")]
FiscalQuarter = Annotated[str, StringConstraints(pattern=r"^FY\d{2}-Q[1-4]$")]
FiscalYear = Annotated[str, StringConstraints(pattern=r"^FY\d{2}$")]
SyntheticSsn = Annotated[str, StringConstraints(pattern=r"^000-\d{2}-\d{4}$")]
"""SSA-invalid area number 000 — can never collide with a real SSN."""


class _Record(BaseModel):
    """Base for all fixture records: immutable and strict about unknown keys."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class Worker(_Record):
    """An employed person. All PII fields are synthetic by construction."""

    worker_id: WorkerId
    legal_name: str
    preferred_name: str
    email: str
    hire_date: date
    ssn: SyntheticSsn
    home_address: str
    cost_center_id: CostCenterId
    position_id: PositionId
    manager_id: WorkerId | None = None
    """``None`` only for the org root (the CEO)."""

    @field_validator("email")
    @classmethod
    def _synthetic_email_domain(cls, value: str) -> str:
        if not value.endswith("@example.com"):
            raise ValueError("worker emails must use the reserved @example.com domain")
        return value


class Position(_Record):
    """A seat in the org. ``worker_id is None`` means the position is open."""

    position_id: PositionId
    job_profile: str
    management_level: ManagementLevel
    cost_center_id: CostCenterId
    worker_id: WorkerId | None = None
    fiscal_year_opened: FiscalYear

    @property
    def is_open(self) -> bool:
        return self.worker_id is None


class CompensationGrade(_Record):
    """Salary band for one (job_profile_family, management_level) pair."""

    grade_id: str
    job_profile_family: str
    management_level: ManagementLevel
    band_min: Decimal
    band_mid: Decimal
    band_max: Decimal

    def contains(self, amount: Decimal) -> bool:
        """True if ``amount`` falls inside ``[band_min, band_max]``."""
        return self.band_min <= amount <= self.band_max


class WorkerCompensation(_Record):
    """A worker's compensation package, joined to ``Worker`` on ``worker_id``."""

    worker_id: WorkerId
    grade_id: str
    base_salary: Decimal
    bonus_target_pct: float
    equity_annual: Decimal


class CostCenter(_Record):
    cost_center_id: CostCenterId
    name: str
    department: str
    region: str


class SupervisoryOrg(_Record):
    """A node in the supervisory-org tree.

    ``member_worker_ids`` holds the direct reports of ``manager_worker_id``;
    the manager belongs to the *parent* org's member list (the CEO, managing
    the root org, belongs to none). ``parent_org_id is None`` marks the root.
    """

    org_id: OrgId
    name: str
    manager_worker_id: WorkerId
    member_worker_ids: list[WorkerId]
    parent_org_id: OrgId | None = None


class ExpensePolicy(_Record):
    """Spend limits for one expense category; drives POLICY_VIOLATION demos."""

    policy_id: str
    category: str
    per_item_limit: Decimal
    per_report_limit: Decimal
    receipt_required_above: Decimal


class DepartmentBudget(_Record):
    """Quarterly budget position for one cost center."""

    cost_center_id: CostCenterId
    fiscal_quarter: FiscalQuarter
    budget: Decimal
    actuals: Decimal
    committed: Decimal
    headcount_budget: int
    headcount_actual: int

    @property
    def remaining(self) -> Decimal:
        """Budget not yet spent or committed — what a new hire must fit into."""
        return self.budget - self.actuals - self.committed
