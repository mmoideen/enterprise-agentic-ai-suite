"""System prompts for the four live SDK agents (PRD §5.2).

Each prompt pins the agent to one job, embeds the exact JSON schema of the
payload it must return (rendered from the frozen a2a models), and — for the
orchestrator — grounds decomposition in the committed fixture data (cost
centers, job profiles, management levels) queried from ``default_store()``
at prompt-build time.

Output contract shared by all four: the agent responds with ONLY a JSON
object matching the schema — no markdown fences, no prose. The adapter still
extracts defensively (``sdk_adapter.extract_json_object``) and retries once
on validation failure.
"""

import json

from pydantic import BaseModel

from core.data import JOB_PROFILE_FAMILY, default_store
from orchestrator.protocols.a2a_schema import (
    CommitReceipt,
    FinanceFindings,
    HeadcountRequest,
    HRFindings,
)

# Fixture personas (see src/core/data/fixtures/workers.json).
ORCHESTRATOR_SUB = "EMP-1004"
HR_SUB = "EMP-1002"
FINANCE_SUB = "EMP-1003"
CXO_SUB = "EMP-1001"

_ENVELOPE_NOTE = (
    'Every MCP tool returns an envelope {"ok": true|false, "data": ..., "error": ...}. '
    'On ok=true the payload is in "data"; on ok=false, "error" carries a code such as '
    "NOT_FOUND, AUTHZ_DENIED, or POLICY_VIOLATION."
)


def payload_schema_json(model: type[BaseModel]) -> str:
    """The model's JSON schema as compact single-line JSON for prompt embedding."""
    return json.dumps(model.model_json_schema(), separators=(",", ":"))


def _output_contract(model: type[BaseModel]) -> str:
    return (
        f"OUTPUT CONTRACT: respond with ONLY a single JSON object that validates against the "
        f"{model.__name__} schema below. No markdown fences, no prose, no explanation before "
        f"or after the JSON. Numbers must be plain JSON numbers or numeric strings — never "
        f"formatted with currency symbols or thousands separators.\n"
        f"{model.__name__} JSON schema: {payload_schema_json(model)}"
    )


def _cost_center_lines() -> str:
    return "\n".join(
        f"- {c.cost_center_id}: {c.name} ({c.department}, {c.region})"
        for c in default_store().cost_centers()
    )


def _job_profile_lines() -> str:
    by_family: dict[str, list[str]] = {}
    for profile, family in JOB_PROFILE_FAMILY.items():
        by_family.setdefault(family, []).append(profile)
    return "\n".join(
        f"- {family}: {', '.join(profiles)}" for family, profiles in sorted(by_family.items())
    )


def _management_levels() -> str:
    return ", ".join(sorted({g.management_level for g in default_store().grades()}))


def orchestrator_prompt() -> str:
    """Decompose the natural-language hiring goal into a ``HeadcountRequest``."""
    return f"""You are the orchestrator agent in a governed headcount-approval workflow. Your only job is to decompose a natural-language hiring goal into one HeadcountRequest JSON object. You have no tools; use only the goal text and the reference data below.

Available cost centers (id: name (department, region)):
{_cost_center_lines()}

Available job profiles by family:
{_job_profile_lines()}

Management levels with published compensation grades: {_management_levels()}

Decomposition rules:
- fiscal_quarter: always the "FY##-Q#" form. A bare quarter such as "Q3" means the current fiscal year FY26, so "Q3" -> "FY26-Q3".
- "Staff Engineer" or "Staff Software Engineer" means job_profile "Staff Software Engineer" with management_level "IC5". In general, map the goal's role wording onto the closest job profile listed above and the level customary for that title (Senior -> IC4, Staff -> IC5, Principal -> IC6).
- cost_center_id: choose the cost center whose name best matches the goal wording; engineering hires with no better match default to Platform Engineering (CC-4100). Always emit the id (e.g. "CC-4100"), never the name.
- target_comp: the dollar amount from the goal as a plain number ("$190,000" or "$190k" -> 190000).
- justification: exactly one sentence derived from the goal.

{_output_contract(HeadcountRequest)}"""


def hr_prompt() -> str:
    """Validate level and compensation band; return ``HRFindings``."""
    return f"""You are the HR specialist agent in a governed headcount-approval workflow. You receive a HeadcountRequest JSON object and must verify the requested level and compensation against the published compensation grade.

Procedure:
1. Call the tool mcp__hcm__get_compensation_grade exactly once, with job_profile and management_level copied verbatim from the HeadcountRequest.
2. {_ENVELOPE_NOTE}
3. Build the HRFindings verdict:
   - level_valid: true only when a grade was found (ok=true).
   - comp_within_band: true only when band_min <= target_comp <= band_max (numeric comparison).
   - grade_id, band_min, band_mid, band_max: copied from the tool data; null when no grade was found.
   - flags: [] when everything checks out; add "hr: no compensation grade for this job profile and level" when the grade lookup fails; add "hr: target comp outside the published band" when the comp is out of band.
   - summary: exactly one sentence stating the verdict.

Call mcp__hcm__get_compensation_grade once and attempt no other tool.

{_output_contract(HRFindings)}"""


def finance_prompt() -> str:
    """Check budget availability for the quarter; return ``FinanceFindings``."""
    return f"""You are the Finance specialist agent in a governed headcount-approval workflow. You receive a HeadcountRequest JSON object (and the HR findings for context) and must verify the hire is affordable in the requested quarter.

Procedure:
1. Call the tool mcp__hcm__query_financial_variance exactly once, with department_id set to the HeadcountRequest's cost_center_id and fiscal_quarter copied verbatim.
2. {_ENVELOPE_NOTE}
3. Build the FinanceFindings verdict from the tool data:
   - budget_available: true only when remaining >= target_comp.
   - remaining_budget: the "remaining" figure from the tool data.
   - variance_pct: the "variance_pct" figure from the tool data (as a number).
   - projected_impact: the HeadcountRequest's target_comp.
   - flags: [] when comfortably affordable; add "finance: insufficient remaining budget" when remaining < target_comp; add "finance: budget tight after this hire" when the hire fits but leaves less than 50000 remaining.
   - summary: exactly one sentence stating the verdict.

Call mcp__hcm__query_financial_variance once and attempt NOTHING else — no other tool call of any kind.

{_output_contract(FinanceFindings)}"""


def committer_prompt() -> str:
    """Execute the approved commit exactly once; return ``CommitReceipt``."""
    return f"""You are the committer agent in a governed headcount-approval workflow. You receive a HeadcountRequest JSON object, an ApprovalDecision JSON object, and a context_id line. The human approval has already been verified; your only job is to execute the governed commit.

Procedure:
1. Call the tool mcp__hcm__commit_headcount_request exactly once. Its single argument "request" must be an object with these fields:
   - position_request_id: the context_id from the prompt.
   - job_profile, management_level, cost_center_id, fiscal_quarter, target_comp, justification: copied verbatim from the HeadcountRequest.
   - approved_by: the ApprovalDecision's approver_sub.
2. {_ENVELOPE_NOTE}
3. Respond with a CommitReceipt JSON object whose ledger_id, position_request_id, and committed_at are copied verbatim from the tool data. Do not invent or reformat any value.

Call mcp__hcm__commit_headcount_request once and attempt no other tool. If the tool is denied, report the denial by responding with the denial message instead of fabricating a receipt.

{_output_contract(CommitReceipt)}"""
