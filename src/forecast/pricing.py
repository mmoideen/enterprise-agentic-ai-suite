"""Model pricing table: Decimal $/MTok rates loaded from a dated JSON config.

Loaders refuse tables without an ``as_of`` date (PRD §3.5) — an undated price
is not defensible in front of a CXO. Rates are ``Decimal`` end-to-end; float
never touches money.
"""

import json
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel


class ModelPricing(BaseModel):
    """Per-model $/MTok rates for the four billed token classes."""

    input: Decimal
    output: Decimal
    cache_write_5m: Decimal
    cache_read: Decimal


class PricingTable(BaseModel):
    """Dated pricing snapshot; embedded verbatim in every forecast output."""

    as_of: str
    source: str
    models: dict[str, ModelPricing]


def load_pricing(path: Path) -> PricingTable:
    """Load and validate a pricing table, rejecting undated ones."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not data.get("as_of"):
        raise ValueError("pricing table missing required as_of date")
    return PricingTable.model_validate(data)


def price_for(table: PricingTable, model: str) -> ModelPricing:
    """Rates for one model, or a remediation-bearing error naming what exists."""
    pricing = table.models.get(model)
    if pricing is None:
        available = ", ".join(sorted(table.models)) or "(none)"
        raise ValueError(
            f"no pricing entry for model '{model}'; available models: {available}. "
            "Hint: add an entry to config/model_pricing.json matching the model "
            "observed in your traces."
        )
    return pricing
