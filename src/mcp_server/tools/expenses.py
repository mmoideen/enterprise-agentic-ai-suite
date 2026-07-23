"""Expense submission with per-category policy enforcement (PRD §4.2)."""

import uuid
from decimal import Decimal
from typing import Any

from pydantic import ValidationError

from core.data import default_store
from core.identity import Principal
from mcp_server.middleware.pipeline import (
    DomainValidationError,
    HandlerResult,
    PolicyViolation,
    RowAccessDenied,
    governed,
)
from mcp_server.schemas import ExpenseLineItem, ExpenseResult


@governed("submit_expense_report", frozenset({"expense.submit.self"}))
async def submit_expense_report(
    principal: Principal,
    *,
    employee_id: str,
    line_items: list[dict[str, Any]],
    total_amount: float,
) -> HandlerResult:
    """Row rule: callers may only submit their own expenses; every line is
    validated against the per-category ``ExpensePolicy`` limits."""
    if principal.sub != employee_id:
        raise RowAccessDenied("can only submit own expenses")

    try:
        items = [ExpenseLineItem.model_validate(item) for item in line_items]
    except ValidationError as exc:
        raise DomainValidationError("one or more line items are malformed") from exc
    if not items:
        raise DomainValidationError("expense report must contain at least one line item")

    total = Decimal(str(total_amount))
    if sum(item.amount for item in items) != total:
        raise DomainValidationError("total_amount does not equal the sum of line items")

    store = default_store()
    per_category_totals: dict[str, Decimal] = {}
    for item in items:
        policy = store.expense_policy(item.category)
        if policy is None:
            raise DomainValidationError("unknown expense category")
        if item.amount > policy.per_item_limit:
            raise PolicyViolation(
                "line item exceeds the per-item limit",
                f"{item.category}.per_item_limit",
            )
        if item.amount > policy.receipt_required_above and not item.description.strip():
            raise PolicyViolation(
                "line item above the receipt threshold requires a receipt description",
                f"{item.category}.receipt_required",
            )
        per_category_totals[item.category] = (
            per_category_totals.get(item.category, Decimal("0")) + item.amount
        )

    for category, category_total in per_category_totals.items():
        policy = store.expense_policy(category)
        if policy is not None and category_total > policy.per_report_limit:
            raise PolicyViolation(
                "report exceeds the per-report limit for a category",
                f"{category}.per_report_limit",
            )

    result = ExpenseResult(
        report_id=f"exp_{uuid.uuid4().hex[:12]}",
        status="submitted",
        total_amount=total,
    )
    return result.model_dump(mode="json"), None
