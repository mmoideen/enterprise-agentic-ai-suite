"""Compensation tools: worker comp profiles and grade-band lookups (PRD §4.2)."""

from core.data import default_store
from core.identity import Principal, Role
from core.policy.relationships import resolve_relationship
from mcp_server.middleware.pipeline import DomainNotFound, HandlerResult, RowAccessDenied, governed
from mcp_server.schemas import (
    CompensationBand,
    CompensationDetails,
    CompensationProfile,
    GradeInfo,
)


@governed("get_employee_compensation", frozenset({"comp.read.self"}))
async def get_employee_compensation(principal: Principal, *, employee_id: str) -> HandlerResult:
    """Row rule: employees may only view themselves; everyone else is
    row-permitted and the field-redaction table enforces what they see."""
    store = default_store()
    worker = store.worker(employee_id)
    comp = store.worker_compensation(employee_id)
    grade = store.grade(comp.grade_id) if comp is not None else None
    if worker is None or comp is None or grade is None:
        raise DomainNotFound("no compensation record for the requested worker")

    relationship = resolve_relationship(store, principal.sub, employee_id)
    if relationship == "other" and principal.role is Role.employee:
        raise RowAccessDenied("caller is not permitted to view this worker's compensation")

    profile = CompensationProfile(
        worker_id=worker.worker_id,
        legal_name=worker.legal_name,
        ssn=worker.ssn,
        home_address=worker.home_address,
        compensation=CompensationDetails(
            base_salary=comp.base_salary,
            bonus_target_pct=comp.bonus_target_pct,
            equity_annual=comp.equity_annual,
            grade_id=comp.grade_id,
        ),
        band=CompensationBand(min=grade.band_min, mid=grade.band_mid, max=grade.band_max),
    )
    return profile.model_dump(mode="json"), ("compensation_profile", relationship)


@governed("get_compensation_grade", frozenset({"comp.read.aggregate"}))
async def get_compensation_grade(
    principal: Principal, *, job_profile: str, management_level: str
) -> HandlerResult:
    """Aggregate band lookup for new-position offers; no redaction needed."""
    grade = default_store().find_grade_for_profile(job_profile, management_level)
    if grade is None:
        raise DomainNotFound("no compensation grade for the requested job profile and level")
    info = GradeInfo(
        grade_id=grade.grade_id,
        job_profile_family=grade.job_profile_family,
        management_level=grade.management_level,
        band_min=grade.band_min,
        band_mid=grade.band_mid,
        band_max=grade.band_max,
    )
    return info.model_dump(mode="json"), None
