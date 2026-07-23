"""Typed, read-only access to the committed synthetic fixtures.

``DataStore`` loads all eight fixture files once, validates referential
integrity (count-based errors only — never PII), and serves the lookups
every module builds on.

Interface note: a sibling package consumes ``manager_id_of`` through a
structural ``Protocol`` — treat its exact signature as frozen.
"""

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from core.data.models import (
    CompensationGrade,
    CostCenter,
    DepartmentBudget,
    ExpensePolicy,
    Position,
    SupervisoryOrg,
    Worker,
    WorkerCompensation,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"

_MAX_CHAIN_DEPTH = 20

JOB_PROFILE_FAMILY: dict[str, str] = {
    # Software Engineering ladder
    "Software Engineer I": "Software Engineering",
    "Software Engineer II": "Software Engineering",
    "Senior Software Engineer": "Software Engineering",
    "Lead Software Engineer": "Software Engineering",
    "Staff Software Engineer": "Software Engineering",
    "Principal Software Engineer": "Software Engineering",
    "Engineering Manager": "Software Engineering",
    "Senior Engineering Manager": "Software Engineering",
    # Data ladder
    "Data Engineer": "Data",
    "Senior Data Engineer": "Data",
    "Staff Data Engineer": "Data",
    "Principal Data Engineer": "Data",
    # Finance ladder
    "Financial Analyst": "Finance",
    "Senior Financial Analyst": "Finance",
    "Lead Financial Analyst": "Finance",
    # Human Resources ladder
    "HR Generalist": "Human Resources",
    "HR Business Partner": "Human Resources",
    "Senior HR Business Partner": "Human Resources",
    # Sales ladder
    "Sales Development Representative": "Sales",
    "Account Executive": "Sales",
    "Senior Account Executive": "Sales",
    # Executive ladder
    "Chief Executive Officer": "Executive",
    "VP, Engineering": "Executive",
    "VP, Finance": "Executive",
    "VP, People": "Executive",
    "VP, Sales": "Executive",
}
"""Explicit job_profile -> job_profile_family mapping used by band lookups."""


def _load(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))


class DataStore:
    """In-memory view over the synthetic fixture set (read-only)."""

    def __init__(self, fixtures_dir: Path | None = None) -> None:
        root = FIXTURES_DIR if fixtures_dir is None else fixtures_dir

        workers = [Worker.model_validate(r) for r in _load(root / "workers.json")]
        positions = [Position.model_validate(r) for r in _load(root / "positions.json")]
        grades = [
            CompensationGrade.model_validate(r) for r in _load(root / "compensation_grades.json")
        ]
        compensation = [
            WorkerCompensation.model_validate(r) for r in _load(root / "worker_compensation.json")
        ]
        cost_centers = [CostCenter.model_validate(r) for r in _load(root / "cost_centers.json")]
        orgs = [SupervisoryOrg.model_validate(r) for r in _load(root / "supervisory_orgs.json")]
        budgets = [
            DepartmentBudget.model_validate(r) for r in _load(root / "department_budgets.json")
        ]
        self._expense_policies = [
            ExpensePolicy.model_validate(r) for r in _load(root / "expense_policies.json")
        ]

        self._workers = {w.worker_id: w for w in workers}
        self._positions = {p.position_id: p for p in positions}
        self._grades = {g.grade_id: g for g in grades}
        self._grades_by_family_level = {
            (g.job_profile_family, g.management_level): g for g in grades
        }
        self._compensation = {c.worker_id: c for c in compensation}
        self._cost_centers = {c.cost_center_id: c for c in cost_centers}
        self._orgs = {o.org_id: o for o in orgs}
        self._budgets = {(b.cost_center_id, b.fiscal_quarter): b for b in budgets}

        self._org_by_member: dict[str, SupervisoryOrg] = {}
        self._org_by_manager: dict[str, SupervisoryOrg] = {}
        for org in orgs:
            self._org_by_manager.setdefault(org.manager_worker_id, org)
            for member_id in org.member_worker_ids:
                self._org_by_member.setdefault(member_id, org)

        # Duplicate identifiers silently collapse when indexing — count them
        # as integrity violations alongside unresolved references.
        duplicates = (
            (len(workers) - len(self._workers))
            + (len(positions) - len(self._positions))
            + (len(grades) - len(self._grades))
            + (len(compensation) - len(self._compensation))
            + (len(cost_centers) - len(self._cost_centers))
            + (len(orgs) - len(self._orgs))
            + (len(budgets) - len(self._budgets))
        )
        self._validate_referential_integrity(duplicates)

    # -- workers ------------------------------------------------------------

    def worker(self, worker_id: str) -> Worker | None:
        return self._workers.get(worker_id)

    def workers(self) -> list[Worker]:
        return list(self._workers.values())

    def worker_compensation(self, worker_id: str) -> WorkerCompensation | None:
        return self._compensation.get(worker_id)

    # -- positions ----------------------------------------------------------

    def position(self, position_id: str) -> Position | None:
        return self._positions.get(position_id)

    def positions(self) -> list[Position]:
        return list(self._positions.values())

    def open_positions(
        self,
        job_profile: str | None = None,
        cost_center_id: str | None = None,
    ) -> list[Position]:
        """Open (unfilled) positions, optionally filtered by profile and cost center."""
        return [
            p
            for p in self._positions.values()
            if p.worker_id is None
            and (job_profile is None or p.job_profile == job_profile)
            and (cost_center_id is None or p.cost_center_id == cost_center_id)
        ]

    # -- compensation grades ------------------------------------------------

    def grade(self, grade_id: str) -> CompensationGrade | None:
        return self._grades.get(grade_id)

    def grades(self) -> list[CompensationGrade]:
        return list(self._grades.values())

    def grade_for(self, job_profile_family: str, management_level: str) -> CompensationGrade | None:
        return self._grades_by_family_level.get((job_profile_family, management_level))

    def find_grade_for_profile(
        self, job_profile: str, management_level: str
    ) -> CompensationGrade | None:
        """Band lookup by job profile (e.g. new-position offers).

        Maps ``job_profile`` to its family via :data:`JOB_PROFILE_FAMILY`;
        unknown profiles return ``None`` rather than guessing.
        """
        family = JOB_PROFILE_FAMILY.get(job_profile)
        if family is None:
            return None
        return self.grade_for(family, management_level)

    # -- cost centers & budgets ---------------------------------------------

    def cost_center(self, cost_center_id: str) -> CostCenter | None:
        return self._cost_centers.get(cost_center_id)

    def cost_centers(self) -> list[CostCenter]:
        return list(self._cost_centers.values())

    def budget(self, cost_center_id: str, fiscal_quarter: str) -> DepartmentBudget | None:
        return self._budgets.get((cost_center_id, fiscal_quarter))

    def budgets(self) -> list[DepartmentBudget]:
        return list(self._budgets.values())

    # -- expense policies ----------------------------------------------------

    def expense_policies(self) -> list[ExpensePolicy]:
        return list(self._expense_policies)

    def expense_policy(self, category: str) -> ExpensePolicy | None:
        for policy in self._expense_policies:
            if policy.category == category:
                return policy
        return None

    # -- supervisory orgs & management chain ---------------------------------

    def org(self, org_id: str) -> SupervisoryOrg | None:
        return self._orgs.get(org_id)

    def orgs(self) -> list[SupervisoryOrg]:
        return list(self._orgs.values())

    def org_of(self, worker_id: str) -> SupervisoryOrg | None:
        """Org the worker belongs to: membership first, else the org they manage.

        The fallback covers the root case — the CEO is a member of no org but
        manages the root org.
        """
        return self._org_by_member.get(worker_id) or self._org_by_manager.get(worker_id)

    def manager_id_of(self, worker_id: str) -> str | None:
        """Immediate manager's worker_id; ``None`` for the org root or unknown ids.

        Frozen interface — consumed by a sibling package via structural Protocol.
        """
        found = self._workers.get(worker_id)
        return found.manager_id if found is not None else None

    def management_chain(self, worker_id: str) -> list[str]:
        """Manager ids walking upward from ``worker_id`` (exclusive) to the root.

        Cycle-guarded and capped at ``_MAX_CHAIN_DEPTH`` hops; either anomaly
        raises ``ValueError`` because it means the fixture org tree is broken.
        """
        chain: list[str] = []
        seen = {worker_id}
        current = self.manager_id_of(worker_id)
        while current is not None:
            if current in seen or len(chain) >= _MAX_CHAIN_DEPTH:
                raise ValueError("management chain is cyclic or exceeds the supported depth")
            chain.append(current)
            seen.add(current)
            current = self.manager_id_of(current)
        return chain

    # -- integrity -----------------------------------------------------------

    def _validate_referential_integrity(self, violations: int) -> None:
        """Every cross-record reference must resolve; raises with counts only (no PII)."""
        for w in self._workers.values():
            if w.manager_id is not None and w.manager_id not in self._workers:
                violations += 1
            if w.cost_center_id not in self._cost_centers:
                violations += 1
            if w.position_id not in self._positions:
                violations += 1
        for p in self._positions.values():
            if p.cost_center_id not in self._cost_centers:
                violations += 1
            if p.worker_id is not None and p.worker_id not in self._workers:
                violations += 1
        for c in self._compensation.values():
            if c.worker_id not in self._workers:
                violations += 1
            if c.grade_id not in self._grades:
                violations += 1
        for org in self._orgs.values():
            if org.manager_worker_id not in self._workers:
                violations += 1
            violations += sum(1 for m in org.member_worker_ids if m not in self._workers)
            if org.parent_org_id is not None and org.parent_org_id not in self._orgs:
                violations += 1
        for b in self._budgets.values():
            if b.cost_center_id not in self._cost_centers:
                violations += 1
        if violations:
            raise ValueError(
                f"fixture referential integrity check failed: {violations} violation(s) "
                "(unresolved or duplicate identifiers)"
            )


@lru_cache(maxsize=1)
def default_store() -> DataStore:
    """Process-wide shared store over the committed fixtures (which are immutable)."""
    return DataStore()
