"""Synthetic Workday-shaped HCM/Financials dataset (PRD §3.1).

Committed fixtures live in ``core/data/fixtures/`` and are produced by the
deterministic generator (``uv run python -m core.data.generate_fixtures``).
``DataStore`` is the typed read-only access layer every module builds on.
"""

from core.data.models import (
    CompensationGrade,
    CostCenter,
    DepartmentBudget,
    ExpensePolicy,
    ManagementLevel,
    Position,
    SupervisoryOrg,
    Worker,
    WorkerCompensation,
)
from core.data.store import FIXTURES_DIR, JOB_PROFILE_FAMILY, DataStore, default_store

__all__ = [
    "FIXTURES_DIR",
    "JOB_PROFILE_FAMILY",
    "CompensationGrade",
    "CostCenter",
    "DataStore",
    "DepartmentBudget",
    "ExpensePolicy",
    "ManagementLevel",
    "Position",
    "SupervisoryOrg",
    "Worker",
    "WorkerCompensation",
    "default_store",
]
