"""Financial variance reporting per cost center and quarter (PRD §4.2)."""

from decimal import Decimal

from core.data import default_store
from core.identity import Principal
from mcp_server.middleware.pipeline import (
    DomainNotFound,
    DomainValidationError,
    HandlerResult,
    governed,
)
from mcp_server.schemas import VarianceReport


@governed("query_financial_variance", frozenset({"variance.read.all"}))
async def query_financial_variance(
    principal: Principal, *, department_id: str, fiscal_quarter: str
) -> HandlerResult:
    """Budget vs actuals vs committed; ``department_id`` is a cost center id."""
    budget = default_store().budget(department_id, fiscal_quarter)
    if budget is None:
        raise DomainNotFound("no budget record for the requested cost center and quarter")
    if budget.budget == 0:
        raise DomainValidationError("budget record has zero budget; variance undefined")

    spent = budget.actuals + budget.committed
    variance_pct = ((spent - budget.budget) / budget.budget * 100).quantize(Decimal("0.1"))
    report = VarianceReport(
        cost_center_id=budget.cost_center_id,
        fiscal_quarter=budget.fiscal_quarter,
        budget=budget.budget,
        actuals=budget.actuals,
        committed=budget.committed,
        remaining=budget.remaining,
        variance_pct=variance_pct,
        headcount_budget=budget.headcount_budget,
        headcount_actual=budget.headcount_actual,
    )
    return report.model_dump(mode="json"), None
