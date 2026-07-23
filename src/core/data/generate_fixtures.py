"""Deterministic generator for the committed synthetic fixture files.

Usage::

    uv run python -m core.data.generate_fixtures

Determinism contract (PRD §3.1): the only source of randomness is
``random.Random(4242)`` — no ``datetime.now``, no ``uuid`` — so regeneration
is byte-identical with the committed fixtures
(``json.dumps(..., sort_keys=True, indent=2)`` plus a trailing newline).

Demo-critical facts (SWE-IC5 band, CC-4100/CC-4200 FY26-Q3 budgets, open
position POS-9001, principals EMP-1001..EMP-1003) are pinned as explicit
constants below, never drawn from the RNG.
"""

import json
import random
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import Any, NamedTuple

from pydantic import BaseModel

from core.data import models

Record = dict[str, Any]

SEED = 4242
FIXTURES_DIR = Path(__file__).parent / "fixtures"

# ---------------------------------------------------------------------------
# Fixed vocabularies (constants, never derived from the RNG)
# ---------------------------------------------------------------------------

FIRST_NAMES = (
    "Aiden",
    "Bianca",
    "Caleb",
    "Daria",
    "Emil",
    "Farah",
    "Gideon",
    "Hana",
    "Imani",
    "Jonas",
    "Kira",
    "Leandro",
    "Maya",
    "Nikhil",
    "Ondine",
    "Petra",
    "Quentin",
    "Renata",
    "Soren",
    "Talia",
    "Ugo",
    "Vera",
    "Wesley",
    "Xiomara",
    "Yusuf",
    "Zelda",
)
LAST_NAMES = (
    "Abernathy",
    "Boulware",
    "Castellanos",
    "Dunmore",
    "Eastwick",
    "Falkner",
    "Greenspan",
    "Holloway",
    "Ibarra",
    "Jamison",
    "Kovacs",
    "Lindqvist",
    "Mercado",
    "Northcutt",
    "Oyelaran",
    "Pemberton",
    "Quintrell",
    "Rosales",
    "Sandoval",
    "Thackeray",
    "Underhill",
    "Valdez",
    "Winslow",
    "Yarrow",
)
FAKE_STREETS = (
    "Demo Terrace",
    "Placeholder Lane",
    "Sample Street",
    "Fixture Avenue",
    "Mock Boulevard",
    "Synthetic Way",
    "Example Road",
    "Specimen Court",
)
FAKE_CITY_LINE = "Springfield, ZZ 00000"

HIRE_WINDOW_START = date(2015, 1, 1)
HIRE_WINDOW_DAYS = 4170  # ~2015-01-01 .. 2026-06-01


class GradeSpec(NamedTuple):
    grade_id: str
    family: str
    level: str
    band_min: int
    band_mid: int
    band_max: int


# SWE-IC5's 165k/195k/225k band is demo-critical: a $190k Staff SWE offer is in band.
GRADES: tuple[GradeSpec, ...] = (
    GradeSpec("SWE-IC1", "Software Engineering", "IC1", 95_000, 105_000, 115_000),
    GradeSpec("SWE-IC2", "Software Engineering", "IC2", 110_000, 122_500, 135_000),
    GradeSpec("SWE-IC3", "Software Engineering", "IC3", 130_000, 145_000, 160_000),
    GradeSpec("SWE-IC4", "Software Engineering", "IC4", 150_000, 170_000, 190_000),
    GradeSpec("SWE-IC5", "Software Engineering", "IC5", 165_000, 195_000, 225_000),
    GradeSpec("SWE-IC6", "Software Engineering", "IC6", 200_000, 235_000, 270_000),
    GradeSpec("SWE-M4", "Software Engineering", "M4", 175_000, 197_500, 220_000),
    GradeSpec("SWE-M5", "Software Engineering", "M5", 205_000, 240_000, 275_000),
    GradeSpec("DATA-IC2", "Data", "IC2", 105_000, 117_500, 130_000),
    GradeSpec("DATA-IC3", "Data", "IC3", 125_000, 140_000, 155_000),
    GradeSpec("DATA-IC4", "Data", "IC4", 145_000, 165_000, 185_000),
    GradeSpec("DATA-IC5", "Data", "IC5", 160_000, 187_500, 215_000),
    GradeSpec("FIN-IC2", "Finance", "IC2", 75_000, 85_000, 95_000),
    GradeSpec("FIN-IC3", "Finance", "IC3", 90_000, 102_500, 115_000),
    GradeSpec("FIN-IC4", "Finance", "IC4", 110_000, 125_000, 140_000),
    GradeSpec("HR-IC2", "Human Resources", "IC2", 70_000, 80_000, 90_000),
    GradeSpec("HR-IC3", "Human Resources", "IC3", 85_000, 97_500, 110_000),
    GradeSpec("HR-IC4", "Human Resources", "IC4", 105_000, 120_000, 135_000),
    GradeSpec("SLS-IC2", "Sales", "IC2", 65_000, 75_000, 85_000),
    GradeSpec("SLS-IC3", "Sales", "IC3", 80_000, 92_500, 105_000),
    GradeSpec("SLS-IC4", "Sales", "IC4", 100_000, 115_000, 130_000),
    GradeSpec("EXEC-M6", "Executive", "M6", 280_000, 330_000, 380_000),
    GradeSpec("EXEC-E8", "Executive", "E8", 420_000, 520_000, 620_000),
)

GRADE_BY_FAMILY_LEVEL = {(g.family, g.level): g for g in GRADES}

JOB_PROFILE_LADDER: dict[tuple[str, str], str] = {
    ("Software Engineering", "IC1"): "Software Engineer I",
    ("Software Engineering", "IC2"): "Software Engineer II",
    ("Software Engineering", "IC3"): "Senior Software Engineer",
    ("Software Engineering", "IC4"): "Lead Software Engineer",
    ("Software Engineering", "IC5"): "Staff Software Engineer",
    ("Software Engineering", "IC6"): "Principal Software Engineer",
    ("Data", "IC2"): "Data Engineer",
    ("Data", "IC3"): "Senior Data Engineer",
    ("Data", "IC4"): "Staff Data Engineer",
    ("Data", "IC5"): "Principal Data Engineer",
    ("Finance", "IC2"): "Financial Analyst",
    ("Finance", "IC3"): "Senior Financial Analyst",
    ("Human Resources", "IC2"): "HR Generalist",
    ("Sales", "IC2"): "Sales Development Representative",
    ("Sales", "IC3"): "Account Executive",
    ("Sales", "IC4"): "Senior Account Executive",
}

BONUS_TARGET_PCT: dict[str, float] = {
    "IC1": 0.05,
    "IC2": 0.05,
    "IC3": 0.08,
    "IC4": 0.1,
    "IC5": 0.12,
    "IC6": 0.15,
    "M4": 0.15,
    "M5": 0.18,
    "M6": 0.25,
    "E8": 0.5,
}

EQUITY_BAND_THOUSANDS: dict[str, tuple[int, int]] = {
    "IC1": (0, 5),
    "IC2": (5, 10),
    "IC3": (10, 20),
    "IC4": (20, 35),
    "IC5": (35, 60),
    "IC6": (60, 90),
    "M4": (30, 50),
    "M5": (60, 90),
    "M6": (120, 180),
    "E8": (400, 600),
}

COST_CENTERS: tuple[dict[str, str], ...] = (
    {
        "cost_center_id": "CC-4100",
        "name": "Platform Engineering",
        "department": "Engineering",
        "region": "North America",
    },
    {
        "cost_center_id": "CC-4200",
        "name": "Mobile Engineering",
        "department": "Engineering",
        "region": "North America",
    },
    {
        "cost_center_id": "CC-4300",
        "name": "Data Platforms",
        "department": "Engineering",
        "region": "EMEA",
    },
    {
        "cost_center_id": "CC-5100",
        "name": "Corporate Finance",
        "department": "Finance",
        "region": "North America",
    },
    {
        "cost_center_id": "CC-6100",
        "name": "People Operations",
        "department": "Human Resources",
        "region": "North America",
    },
    {
        "cost_center_id": "CC-7100",
        "name": "Field Sales",
        "department": "Sales",
        "region": "North America",
    },
)


class OrgSpec(NamedTuple):
    org_id: str
    name: str
    manager_worker_id: str
    parent_org_id: str | None


ORGS: tuple[OrgSpec, ...] = (
    OrgSpec("ORG-1000", "Executive Leadership", "EMP-1001", None),
    OrgSpec("ORG-2000", "Engineering", "EMP-1004", "ORG-1000"),
    OrgSpec("ORG-2100", "Platform Engineering", "EMP-1008", "ORG-2000"),
    OrgSpec("ORG-2200", "Mobile Engineering", "EMP-1009", "ORG-2000"),
    OrgSpec("ORG-2300", "Data Platforms", "EMP-1010", "ORG-2000"),
    OrgSpec("ORG-3000", "Finance", "EMP-1005", "ORG-1000"),
    OrgSpec("ORG-4000", "People", "EMP-1006", "ORG-1000"),
    OrgSpec("ORG-5000", "Sales", "EMP-1007", "ORG-1000"),
)


class Principal(NamedTuple):
    """A pinned, named worker the demos depend on."""

    worker_id: str
    first: str
    last: str
    job_profile: str
    level: str
    family: str
    cost_center_id: str
    manager_id: str | None
    member_of: str | None
    hire_date: str


PRINCIPALS: tuple[Principal, ...] = (
    # EMP-1001: CEO, org root — the only worker with manager_id None.
    Principal(
        "EMP-1001",
        "Avery",
        "Sterling",
        "Chief Executive Officer",
        "E8",
        "Executive",
        "CC-5100",
        None,
        None,
        "2015-03-02",
    ),
    # EMP-1002: HR partner persona used across the suite.
    Principal(
        "EMP-1002",
        "Harper",
        "Nguyen",
        "Senior HR Business Partner",
        "IC4",
        "Human Resources",
        "CC-6100",
        "EMP-1006",
        "ORG-4000",
        "2019-08-12",
    ),
    # EMP-1003: finance analyst persona used across the suite.
    Principal(
        "EMP-1003",
        "Rowan",
        "Patel",
        "Senior Financial Analyst",
        "IC3",
        "Finance",
        "CC-5100",
        "EMP-1005",
        "ORG-3000",
        "2021-02-01",
    ),
    Principal(
        "EMP-1004",
        "Jordan",
        "Blake",
        "VP, Engineering",
        "M6",
        "Executive",
        "CC-4100",
        "EMP-1001",
        "ORG-1000",
        "2016-05-16",
    ),
    Principal(
        "EMP-1005",
        "Morgan",
        "Ellis",
        "VP, Finance",
        "M6",
        "Executive",
        "CC-5100",
        "EMP-1001",
        "ORG-1000",
        "2017-01-09",
    ),
    Principal(
        "EMP-1006",
        "Samira",
        "Holt",
        "VP, People",
        "M6",
        "Executive",
        "CC-6100",
        "EMP-1001",
        "ORG-1000",
        "2018-04-23",
    ),
    Principal(
        "EMP-1007",
        "Dakota",
        "Reeves",
        "VP, Sales",
        "M6",
        "Executive",
        "CC-7100",
        "EMP-1001",
        "ORG-1000",
        "2018-10-01",
    ),
    Principal(
        "EMP-1008",
        "Elliot",
        "Marsh",
        "Senior Engineering Manager",
        "M5",
        "Software Engineering",
        "CC-4100",
        "EMP-1004",
        "ORG-2000",
        "2018-06-11",
    ),
    Principal(
        "EMP-1009",
        "Noa",
        "Lindberg",
        "Engineering Manager",
        "M4",
        "Software Engineering",
        "CC-4200",
        "EMP-1004",
        "ORG-2000",
        "2019-11-04",
    ),
    Principal(
        "EMP-1010",
        "Casey",
        "Vaughn",
        "Engineering Manager",
        "M4",
        "Software Engineering",
        "CC-4300",
        "EMP-1004",
        "ORG-2000",
        "2020-02-17",
    ),
    # A filled Staff SWE seat in Platform Engineering, for band comparisons.
    Principal(
        "EMP-1011",
        "Riley",
        "Okafor",
        "Staff Software Engineer",
        "IC5",
        "Software Engineering",
        "CC-4100",
        "EMP-1008",
        "ORG-2100",
        "2020-09-14",
    ),
)


class TeamSpec(NamedTuple):
    """RNG-generated members of one supervisory org."""

    org_id: str
    cost_center_id: str
    manager_id: str
    family: str
    headcount: int
    levels: tuple[str, ...]
    weights: tuple[int, ...]


# Cost-center totals are load-bearing: CC-4100 must land on 27 filled seats
# and CC-4200 on 18 (pinned FY26-Q3 headcount_actual values below).
TEAM_PLAN: tuple[TeamSpec, ...] = (
    TeamSpec(
        "ORG-2100",
        "CC-4100",
        "EMP-1008",
        "Software Engineering",
        24,
        ("IC1", "IC2", "IC3", "IC4", "IC5", "IC6"),
        (2, 6, 7, 5, 3, 1),
    ),
    TeamSpec(
        "ORG-2200",
        "CC-4200",
        "EMP-1009",
        "Software Engineering",
        17,
        ("IC1", "IC2", "IC3", "IC4", "IC5"),
        (2, 6, 5, 3, 1),
    ),
    TeamSpec(
        "ORG-2300", "CC-4300", "EMP-1010", "Data", 4, ("IC2", "IC3", "IC4", "IC5"), (1, 2, 1, 1)
    ),
    TeamSpec("ORG-3000", "CC-5100", "EMP-1005", "Finance", 1, ("IC2",), (1,)),
    TeamSpec("ORG-4000", "CC-6100", "EMP-1006", "Human Resources", 1, ("IC2",), (1,)),
    TeamSpec("ORG-5000", "CC-7100", "EMP-1007", "Sales", 3, ("IC2", "IC3", "IC4"), (2, 2, 1)),
)


class OpenPositionSpec(NamedTuple):
    position_id: str
    job_profile: str
    level: str
    cost_center_id: str
    fiscal_year_opened: str


# One open seat per (headcount_budget - headcount_actual) gap. POS-9001 is
# the demo's open Staff SWE requisition in Platform Engineering.
OPEN_POSITIONS: tuple[OpenPositionSpec, ...] = (
    OpenPositionSpec("POS-9001", "Staff Software Engineer", "IC5", "CC-4100", "FY26"),
    OpenPositionSpec("POS-9002", "Senior Software Engineer", "IC3", "CC-4100", "FY26"),
    OpenPositionSpec("POS-9003", "Software Engineer II", "IC2", "CC-4100", "FY25"),
    OpenPositionSpec("POS-9004", "Senior Data Engineer", "IC3", "CC-4300", "FY26"),
    OpenPositionSpec("POS-9005", "Financial Analyst", "IC2", "CC-5100", "FY26"),
    OpenPositionSpec("POS-9006", "Account Executive", "IC3", "CC-7100", "FY25"),
)

# Demo-critical budget rows (PRD §3.1 / M2 scenario):
#   CC-4100 FY26-Q3 remaining = 2.4M - 1.15M - 0.6M = 650k  -> CAN afford $190k.
#   CC-4200 FY26-Q3 remaining = 0.9M - 0.7M - 0.15M =  50k  -> CANNOT afford $190k.
PINNED_BUDGETS: dict[tuple[str, str], dict[str, int]] = {
    ("CC-4100", "FY26-Q3"): {
        "budget": 2_400_000,
        "actuals": 1_150_000,
        "committed": 600_000,
        "headcount_budget": 30,
        "headcount_actual": 27,
    },
    ("CC-4200", "FY26-Q3"): {
        "budget": 900_000,
        "actuals": 700_000,
        "committed": 150_000,
        "headcount_budget": 18,
        "headcount_actual": 18,
    },
}

BASE_QUARTERLY_BUDGET: dict[str, int] = {
    "CC-4100": 2_400_000,
    "CC-4200": 900_000,
    "CC-4300": 780_000,
    "CC-5100": 460_000,
    "CC-6100": 340_000,
    "CC-7100": 620_000,
}

EXPENSE_POLICIES: tuple[Record, ...] = (
    {
        "policy_id": "EXP-TRAVEL",
        "category": "travel",
        "per_item_limit": 450,
        "per_report_limit": 4000,
        "receipt_required_above": 25,
    },
    {
        "policy_id": "EXP-MEALS",
        "category": "meals",
        "per_item_limit": 75,
        "per_report_limit": 500,
        "receipt_required_above": 25,
    },
    {
        "policy_id": "EXP-EQUIPMENT",
        "category": "equipment",
        "per_item_limit": 2500,
        "per_report_limit": 3500,
        "receipt_required_above": 50,
    },
    {
        "policy_id": "EXP-SOFTWARE",
        "category": "software",
        "per_item_limit": 1200,
        "per_report_limit": 2400,
        "receipt_required_above": 0,
    },
)

FIXTURE_MODELS: dict[str, type[BaseModel]] = {
    "workers.json": models.Worker,
    "positions.json": models.Position,
    "compensation_grades.json": models.CompensationGrade,
    "worker_compensation.json": models.WorkerCompensation,
    "cost_centers.json": models.CostCenter,
    "supervisory_orgs.json": models.SupervisoryOrg,
    "expense_policies.json": models.ExpensePolicy,
    "department_budgets.json": models.DepartmentBudget,
}

# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


class _WorkerMeta(NamedTuple):
    """Per-worker facts the position/compensation/org builders reuse."""

    worker_id: str
    job_profile: str
    level: str
    family: str
    cost_center_id: str
    member_of: str | None
    hire_date: str


def _fresh_ssn(rng: random.Random, used: set[str]) -> str:
    while True:
        candidate = f"000-{rng.randrange(100):02d}-{rng.randrange(10_000):04d}"
        if candidate not in used:
            used.add(candidate)
            return candidate


def _fresh_name(rng: random.Random, used: set[tuple[str, str]]) -> tuple[str, str]:
    while True:
        pair = (rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES))
        if pair not in used:
            used.add(pair)
            return pair


def _whole_thousands(amount: int) -> int:
    return amount // 1000 * 1000


def _build_workers(rng: random.Random) -> tuple[list[Record], list[_WorkerMeta]]:
    used_names = {(p.first, p.last) for p in PRINCIPALS}
    used_ssns: set[str] = set()
    used_emails: set[str] = set()
    workers: list[Record] = []
    metas: list[_WorkerMeta] = []

    def add_worker(
        worker_id: str,
        first: str,
        last: str,
        hire_date_iso: str,
        cost_center_id: str,
        manager_id: str | None,
        job_profile: str,
        level: str,
        family: str,
        member_of: str | None,
    ) -> None:
        email = f"{first.lower()}.{last.lower()}.{worker_id[4:]}@example.com"
        if email in used_emails:  # defensive; worker_id suffix makes these unique
            raise ValueError("generated a duplicate synthetic email")
        used_emails.add(email)
        workers.append(
            {
                "worker_id": worker_id,
                "legal_name": f"{first} {last}",
                "preferred_name": first,
                "email": email,
                "hire_date": hire_date_iso,
                "ssn": _fresh_ssn(rng, used_ssns),
                "home_address": f"{rng.randrange(100, 1000)} {rng.choice(FAKE_STREETS)}, {FAKE_CITY_LINE}",
                "cost_center_id": cost_center_id,
                "position_id": f"POS-{worker_id[4:]}",
                "manager_id": manager_id,
            }
        )
        metas.append(
            _WorkerMeta(
                worker_id, job_profile, level, family, cost_center_id, member_of, hire_date_iso
            )
        )

    for p in PRINCIPALS:
        add_worker(
            p.worker_id,
            p.first,
            p.last,
            p.hire_date,
            p.cost_center_id,
            p.manager_id,
            p.job_profile,
            p.level,
            p.family,
            p.member_of,
        )

    next_id = 1012
    for team in TEAM_PLAN:
        levels = rng.choices(team.levels, weights=team.weights, k=team.headcount)
        for level in levels:
            worker_id = f"EMP-{next_id}"
            next_id += 1
            first, last = _fresh_name(rng, used_names)
            hired = HIRE_WINDOW_START + timedelta(days=rng.randrange(HIRE_WINDOW_DAYS))
            add_worker(
                worker_id,
                first,
                last,
                hired.isoformat(),
                team.cost_center_id,
                team.manager_id,
                JOB_PROFILE_LADDER[(team.family, level)],
                level,
                team.family,
                team.org_id,
            )
    return workers, metas


def _build_positions(metas: list[_WorkerMeta]) -> list[Record]:
    positions: list[Record] = [
        {
            "position_id": f"POS-{m.worker_id[4:]}",
            "job_profile": m.job_profile,
            "management_level": m.level,
            "cost_center_id": m.cost_center_id,
            "worker_id": m.worker_id,
            "fiscal_year_opened": f"FY{int(m.hire_date[:4]) % 100:02d}",
        }
        for m in metas
    ]
    positions.extend(
        {
            "position_id": o.position_id,
            "job_profile": o.job_profile,
            "management_level": o.level,
            "cost_center_id": o.cost_center_id,
            "worker_id": None,
            "fiscal_year_opened": o.fiscal_year_opened,
        }
        for o in OPEN_POSITIONS
    )
    return positions


def _build_compensation(rng: random.Random, metas: list[_WorkerMeta]) -> list[Record]:
    records: list[Record] = []
    for m in metas:
        grade = GRADE_BY_FAMILY_LEVEL[(m.family, m.level)]
        salary_steps = (grade.band_max - grade.band_min) // 1000
        equity_lo, equity_hi = EQUITY_BAND_THOUSANDS[m.level]
        records.append(
            {
                "worker_id": m.worker_id,
                "grade_id": grade.grade_id,
                "base_salary": grade.band_min + rng.randrange(salary_steps + 1) * 1000,
                "bonus_target_pct": BONUS_TARGET_PCT[m.level],
                "equity_annual": rng.randrange(equity_lo, equity_hi + 1) * 1000,
            }
        )
    return records


def _build_orgs(metas: list[_WorkerMeta]) -> list[Record]:
    members: dict[str, list[str]] = {o.org_id: [] for o in ORGS}
    for m in metas:
        if m.member_of is not None:
            members[m.member_of].append(m.worker_id)
    return [
        {
            "org_id": o.org_id,
            "name": o.name,
            "manager_worker_id": o.manager_worker_id,
            "member_worker_ids": members[o.org_id],
            "parent_org_id": o.parent_org_id,
        }
        for o in ORGS
    ]


def _build_budgets(rng: random.Random, metas: list[_WorkerMeta]) -> list[Record]:
    filled = Counter(m.cost_center_id for m in metas)
    open_seats = Counter(o.cost_center_id for o in OPEN_POSITIONS)
    records: list[Record] = []
    for cc in COST_CENTERS:
        ccid = cc["cost_center_id"]
        base = BASE_QUARTERLY_BUDGET[ccid]
        drift = base // 50_000 * 1000  # ~2% per quarter, kept on whole thousands
        current = filled[ccid]
        planned = current + open_seats[ccid]
        for quarter_num in (1, 2, 3, 4):
            fiscal_quarter = f"FY26-Q{quarter_num}"
            pinned = PINNED_BUDGETS.get((ccid, fiscal_quarter))
            if pinned is not None:
                # Self-check: the worker/open-position plan must stay
                # consistent with the pinned demo headcount numbers.
                if pinned["headcount_actual"] != current or pinned["headcount_budget"] != planned:
                    raise ValueError("worker plan drifted from the pinned demo budget headcounts")
                records.append({"cost_center_id": ccid, "fiscal_quarter": fiscal_quarter, **pinned})
                continue
            budget = base + (quarter_num - 3) * drift + rng.randrange(-15, 16) * 1000
            if quarter_num <= 2:  # closed quarters: mostly spent, little still committed
                actuals = _whole_thousands(budget * rng.randrange(88, 98) // 100)
                committed = _whole_thousands(budget * rng.randrange(1, 5) // 100)
                headcount_actual = max(1, current - rng.randrange(0, 3))
            elif quarter_num == 3:  # current quarter: mid-quarter burn
                actuals = _whole_thousands(budget * rng.randrange(45, 61) // 100)
                committed = _whole_thousands(budget * rng.randrange(15, 29) // 100)
                headcount_actual = current
            else:  # next quarter: early spend, plenty committed
                actuals = _whole_thousands(budget * rng.randrange(4, 11) // 100)
                committed = _whole_thousands(budget * rng.randrange(18, 31) // 100)
                headcount_actual = current
            records.append(
                {
                    "cost_center_id": ccid,
                    "fiscal_quarter": fiscal_quarter,
                    "budget": budget,
                    "actuals": actuals,
                    "committed": committed,
                    "headcount_budget": planned,
                    "headcount_actual": headcount_actual,
                }
            )
    return records


def build_dataset() -> dict[str, list[Record]]:
    """Assemble every fixture file's records, in a fixed deterministic order."""
    rng = random.Random(SEED)
    workers, metas = _build_workers(rng)
    return {
        "workers.json": workers,
        "positions.json": _build_positions(metas),
        "compensation_grades.json": [
            {
                "grade_id": g.grade_id,
                "job_profile_family": g.family,
                "management_level": g.level,
                "band_min": g.band_min,
                "band_mid": g.band_mid,
                "band_max": g.band_max,
            }
            for g in GRADES
        ],
        "worker_compensation.json": _build_compensation(rng, metas),
        "cost_centers.json": [dict(cc) for cc in COST_CENTERS],
        "supervisory_orgs.json": _build_orgs(metas),
        "expense_policies.json": [dict(p) for p in EXPENSE_POLICIES],
        "department_budgets.json": _build_budgets(rng, metas),
    }


def _validate(dataset: dict[str, list[Record]]) -> None:
    """Round-trip every record through its pydantic model to catch drift early."""
    if set(dataset) != set(FIXTURE_MODELS):
        raise ValueError("dataset files do not match the expected fixture set")
    for filename, records in dataset.items():
        model = FIXTURE_MODELS[filename]
        for record in records:
            model.model_validate(record)


def write_fixtures(dest: Path) -> dict[str, int]:
    """Generate, validate, and write all eight fixture files under ``dest``.

    Returns per-file record counts in write order. Output is byte-stable:
    ``json.dumps(..., sort_keys=True, indent=2)`` plus a trailing newline,
    written as UTF-8 bytes so platform newline translation cannot interfere.
    """
    dataset = build_dataset()
    _validate(dataset)
    dest.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    for filename, records in dataset.items():
        payload = json.dumps(records, indent=2, sort_keys=True) + "\n"
        (dest / filename).write_bytes(payload.encode("utf-8"))
        counts[filename] = len(records)
    return counts


def main() -> None:
    counts = write_fixtures(FIXTURES_DIR)
    for filename, count in counts.items():
        print(f"wrote {FIXTURES_DIR / filename} — {count} records")


if __name__ == "__main__":
    main()
