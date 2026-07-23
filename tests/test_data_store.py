"""W1a data-layer tests: fixture integrity, demo-critical facts, determinism (PRD §3.1)."""

import json
import re
from decimal import Decimal
from pathlib import Path

import pytest

from core.data import FIXTURES_DIR, JOB_PROFILE_FAMILY, DataStore
from core.data.generate_fixtures import write_fixtures

EXPECTED_COUNTS = {
    "workers.json": 61,
    "positions.json": 67,
    "compensation_grades.json": 23,
    "worker_compensation.json": 61,
    "cost_centers.json": 6,
    "supervisory_orgs.json": 8,
    "expense_policies.json": 4,
    "department_budgets.json": 24,
}

SSN_RE = re.compile(r"^000-\d{2}-\d{4}$")


@pytest.fixture(scope="module")
def store() -> DataStore:
    # Constructing the store also runs the referential-integrity validation.
    return DataStore()


# ---------------------------------------------------------------------------
# Fixture integrity
# ---------------------------------------------------------------------------


def test_committed_fixture_record_counts() -> None:
    for filename, expected in EXPECTED_COUNTS.items():
        records = json.loads((FIXTURES_DIR / filename).read_text(encoding="utf-8"))
        assert len(records) == expected, filename


def test_store_loads_all_entities(store: DataStore) -> None:
    assert len(store.workers()) == EXPECTED_COUNTS["workers.json"]
    assert len(store.positions()) == EXPECTED_COUNTS["positions.json"]
    assert len(store.grades()) == EXPECTED_COUNTS["compensation_grades.json"]
    assert len(store.cost_centers()) == EXPECTED_COUNTS["cost_centers.json"]
    assert len(store.orgs()) == EXPECTED_COUNTS["supervisory_orgs.json"]
    assert len(store.budgets()) == EXPECTED_COUNTS["department_budgets.json"]
    assert len(store.expense_policies()) == EXPECTED_COUNTS["expense_policies.json"]


def test_referential_integrity_violation_raises_counted_error(tmp_path: Path) -> None:
    write_fixtures(tmp_path)
    workers = json.loads((tmp_path / "workers.json").read_text(encoding="utf-8"))
    workers[5]["manager_id"] = "EMP-9999"  # dangling reference
    (tmp_path / "workers.json").write_text(json.dumps(workers), encoding="utf-8")
    with pytest.raises(ValueError, match=r"integrity check failed: 1 violation"):
        DataStore(fixtures_dir=tmp_path)


def test_every_worker_has_compensation_within_their_band(store: DataStore) -> None:
    for worker in store.workers():
        comp = store.worker_compensation(worker.worker_id)
        assert comp is not None, worker.worker_id
        grade = store.grade(comp.grade_id)
        assert grade is not None, comp.grade_id
        assert grade.contains(comp.base_salary), worker.worker_id


def test_every_position_profile_maps_to_a_real_grade(store: DataStore) -> None:
    for position in store.positions():
        family = JOB_PROFILE_FAMILY.get(position.job_profile)
        assert family is not None, position.job_profile
        grade = store.find_grade_for_profile(position.job_profile, position.management_level)
        assert grade is not None, position.position_id
        assert grade.job_profile_family == family


# ---------------------------------------------------------------------------
# Demo-critical facts
# ---------------------------------------------------------------------------


def test_swe_ic5_band_is_pinned_so_190k_is_within_band(store: DataStore) -> None:
    lookups = (
        store.grade("SWE-IC5"),
        store.grade_for("Software Engineering", "IC5"),
        store.find_grade_for_profile("Staff Software Engineer", "IC5"),
    )
    for grade in lookups:
        assert grade is not None
        assert grade.grade_id == "SWE-IC5"
        assert grade.job_profile_family == "Software Engineering"
        assert grade.management_level == "IC5"
        assert grade.band_min == Decimal(165_000)
        assert grade.band_mid == Decimal(195_000)
        assert grade.band_max == Decimal(225_000)
        assert grade.contains(Decimal(190_000))
    assert store.find_grade_for_profile("Underwater Basket Weaver", "IC5") is None


def test_cc4100_q3_budget_can_afford_the_190k_offer(store: DataStore) -> None:
    cc = store.cost_center("CC-4100")
    assert cc is not None
    assert cc.name == "Platform Engineering"
    assert cc.department == "Engineering"
    budget = store.budget("CC-4100", "FY26-Q3")
    assert budget is not None
    assert budget.budget == Decimal(2_400_000)
    assert budget.actuals == Decimal(1_150_000)
    assert budget.committed == Decimal(600_000)
    assert budget.remaining == Decimal(650_000)
    assert budget.remaining >= Decimal(190_000)
    assert budget.headcount_budget == 30
    assert budget.headcount_actual == 27


def test_cc4200_q3_budget_cannot_afford_the_190k_offer(store: DataStore) -> None:
    cc = store.cost_center("CC-4200")
    assert cc is not None
    assert cc.name == "Mobile Engineering"
    budget = store.budget("CC-4200", "FY26-Q3")
    assert budget is not None
    assert budget.budget == Decimal(900_000)
    assert budget.actuals == Decimal(700_000)
    assert budget.committed == Decimal(150_000)
    assert budget.remaining == Decimal(50_000)
    assert budget.remaining < Decimal(190_000)
    assert budget.headcount_budget == 18
    assert budget.headcount_actual == 18


def test_pos_9001_is_an_open_staff_swe_seat_in_platform(store: DataStore) -> None:
    position = store.position("POS-9001")
    assert position is not None
    assert position.worker_id is None
    assert position.is_open
    assert position.job_profile == "Staff Software Engineer"
    assert position.management_level == "IC5"
    assert position.cost_center_id == "CC-4100"


def test_open_positions_filtering(store: DataStore) -> None:
    all_open = store.open_positions()
    assert len(all_open) == 6
    assert all(p.worker_id is None for p in all_open)
    staff = store.open_positions(job_profile="Staff Software Engineer", cost_center_id="CC-4100")
    assert [p.position_id for p in staff] == ["POS-9001"]
    assert store.open_positions(cost_center_id="CC-4200") == []  # fully staffed — denial demo


def test_named_principals_exist_with_sensible_roles(store: DataStore) -> None:
    ceo = store.worker("EMP-1001")
    assert ceo is not None
    assert ceo.manager_id is None
    ceo_org = store.org_of("EMP-1001")
    assert ceo_org is not None
    assert ceo_org.parent_org_id is None  # CEO anchors the root org
    assert ceo_org.manager_worker_id == "EMP-1001"

    hr = store.worker("EMP-1002")
    assert hr is not None
    hr_position = store.position(hr.position_id)
    assert hr_position is not None
    assert hr_position.job_profile == "Senior HR Business Partner"
    hr_cc = store.cost_center(hr.cost_center_id)
    assert hr_cc is not None
    assert hr_cc.department == "Human Resources"

    analyst = store.worker("EMP-1003")
    assert analyst is not None
    analyst_position = store.position(analyst.position_id)
    assert analyst_position is not None
    assert analyst_position.job_profile == "Senior Financial Analyst"
    analyst_cc = store.cost_center(analyst.cost_center_id)
    assert analyst_cc is not None
    assert analyst_cc.department == "Finance"


def test_ceo_is_the_only_root(store: DataStore) -> None:
    roots = [w.worker_id for w in store.workers() if w.manager_id is None]
    assert roots == ["EMP-1001"]


def test_all_pii_is_synthetic_only(store: DataStore) -> None:
    emails: set[str] = set()
    for worker in store.workers():
        assert SSN_RE.fullmatch(worker.ssn), worker.worker_id
        assert worker.email.endswith("@example.com"), worker.worker_id
        emails.add(worker.email)
        assert worker.home_address.endswith("Springfield, ZZ 00000"), worker.worker_id
    assert len(emails) == len(store.workers())  # unique emails


def test_budgets_exist_for_all_cost_centers_and_quarters(store: DataStore) -> None:
    for cc in store.cost_centers():
        for quarter_num in (1, 2, 3, 4):
            budget = store.budget(cc.cost_center_id, f"FY26-Q{quarter_num}")
            assert budget is not None, (cc.cost_center_id, quarter_num)
            assert budget.budget > 0
            assert budget.headcount_budget >= budget.headcount_actual >= 1


def test_expense_policies_cover_the_four_categories(store: DataStore) -> None:
    categories = {p.category for p in store.expense_policies()}
    assert categories == {"travel", "meals", "equipment", "software"}
    travel = store.expense_policy("travel")
    assert travel is not None
    assert travel.policy_id == "EXP-TRAVEL"
    assert travel.per_item_limit < travel.per_report_limit
    assert store.expense_policy("groceries") is None


# ---------------------------------------------------------------------------
# Org tree and management chains
# ---------------------------------------------------------------------------


def test_manager_id_of_protocol_surface(store: DataStore) -> None:
    assert store.manager_id_of("EMP-1011") == "EMP-1008"
    assert store.manager_id_of("EMP-1001") is None  # root
    assert store.manager_id_of("EMP-9999") is None  # unknown


def test_management_chain_of_an_ic_ends_at_the_ceo(store: DataStore) -> None:
    assert store.management_chain("EMP-1011") == ["EMP-1008", "EMP-1004", "EMP-1001"]
    assert store.management_chain("EMP-1001") == []
    for worker in store.workers():
        if worker.worker_id == "EMP-1001":
            continue
        chain = store.management_chain(worker.worker_id)
        assert chain, worker.worker_id
        assert chain[-1] == "EMP-1001", worker.worker_id


def test_org_membership_is_consistent_with_manager_ids(store: DataStore) -> None:
    seen: set[str] = set()
    for org in store.orgs():
        manager = store.worker(org.manager_worker_id)
        assert manager is not None, org.org_id
        for member_id in org.member_worker_ids:
            assert member_id not in seen, member_id  # exactly one org per worker
            seen.add(member_id)
            member = store.worker(member_id)
            assert member is not None, member_id
            assert member.manager_id == org.manager_worker_id, member_id
    everyone_but_ceo = {w.worker_id for w in store.workers()} - {"EMP-1001"}
    assert seen == everyone_but_ceo


def test_org_of_membership_and_root_fallback(store: DataStore) -> None:
    platform = store.org_of("EMP-1011")
    assert platform is not None
    assert platform.org_id == "ORG-2100"
    root = store.org_of("EMP-1001")  # member of no org; falls back to the org managed
    assert root is not None
    assert root.org_id == "ORG-1000"
    assert store.org_of("EMP-9999") is None


# ---------------------------------------------------------------------------
# Generator determinism
# ---------------------------------------------------------------------------


def test_regeneration_is_byte_identical_with_committed_fixtures(tmp_path: Path) -> None:
    counts = write_fixtures(tmp_path)
    assert counts == EXPECTED_COUNTS
    committed = sorted(p.name for p in FIXTURES_DIR.glob("*.json"))
    assert committed == sorted(EXPECTED_COUNTS)
    for filename in committed:
        regenerated = (tmp_path / filename).read_bytes()
        assert regenerated == (FIXTURES_DIR / filename).read_bytes(), filename
        assert regenerated.endswith(b"]\n"), filename  # trailing newline contract
