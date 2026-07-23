"""Forecast inputs with explicit provenance (PRD §6.2).

Every quantity the forecast consumes is either *measured* from telemetry, an
engine *default*, or a user-supplied *flag* value. The ``AssumptionRegistry``
records which, so the rendered blueprint can print a complete assumptions
appendix instead of asking the reader to trust unlabeled numbers.
"""

import json
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

CacheScenario = Literal["zero", "measured", "optimized"]
Mode = Literal["sandbox", "production"]

ALL_CACHE_SCENARIOS: tuple[CacheScenario, ...] = ("zero", "measured", "optimized")

DEFAULT_RUNS_PER_USER_PER_MONTH = 2.0


class Provenance(StrEnum):
    """Where a forecast input came from."""

    measured = "measured"
    default = "default"
    flag = "flag"


class Assumption(BaseModel):
    """One resolved input, ready for the blueprint's assumptions appendix."""

    name: str
    value: str
    provenance: Provenance
    note: str = ""


def _display(value: object) -> str:
    if isinstance(value, list | tuple):
        return ", ".join(str(item) for item in value)
    return str(value)


class AssumptionRegistry:
    """Collects every resolved input; idempotent by name (last write wins)."""

    def __init__(self) -> None:
        self._by_name: dict[str, Assumption] = {}

    def record(self, name: str, value: object, provenance: Provenance, note: str = "") -> None:
        self._by_name[name] = Assumption(
            name=name, value=_display(value), provenance=provenance, note=note
        )

    def as_list(self) -> list[Assumption]:
        return [self._by_name[name] for name in sorted(self._by_name)]


class ForecastInputs(BaseModel):
    """Resolved knobs of the forecast model (PRD §6.3 symbols in parentheses)."""

    seats: list[int] = Field(default_factory=lambda: [100, 10_000], min_length=1)
    growth: float = Field(default=0.30, description="g — YoY volume growth, compounded monthly.")
    horizon_months: int = Field(default=36, ge=1, description="M — forecast horizon.")
    cache_scenarios: list[CacheScenario] = Field(
        default_factory=lambda: list(ALL_CACHE_SCENARIOS), min_length=1
    )
    mode: Mode = "sandbox"
    h_opt: float = Field(default=0.85, description="Optimized-scenario cache-hit fraction.")
    burst_factor: float = Field(default=3.0, description="k — peak-vs-mean demand multiplier.")
    workdays_per_month: int = 21
    peak_hours_per_day: int = 8
    analysis_month: int = Field(default=12, ge=1, description="m* — capacity analysis month.")
    concurrency_safety: float = Field(default=1.5, description="Pool sizing margin over L.")
    runs_per_user_per_month: dict[str, float] = Field(
        default_factory=dict, description="R_w per workflow, from benchmarks config."
    )
    manual_baseline_minutes: dict[str, float] = Field(
        default_factory=dict,
        description="Illustrative manual-process baselines per workflow, from benchmarks config.",
    )

    @field_validator("horizon_months")
    @classmethod
    def _horizon_covers_year_one(cls, value: int) -> int:
        """Year-1 totals are always reported, so the horizon must reach month 12."""
        if value < 12:
            raise ValueError("horizon_months must be >= 12 (year-1 totals are reported)")
        return value


_BENCHMARK_FIELDS = ("runs_per_user_per_month", "manual_baseline_minutes")


def resolve_inputs(
    cli_kwargs: Mapping[str, object | None],
    benchmarks_path: Path,
    registry: AssumptionRegistry,
) -> ForecastInputs:
    """Merge CLI flags over engine defaults and benchmarks, recording provenance.

    ``cli_kwargs`` maps ``ForecastInputs`` field names to the value the user
    passed, or ``None`` when the flag was omitted — omitted fields fall back
    to the model default and are recorded with ``provenance=default``.
    Benchmark-derived quantities (``runs_per_user_per_month``,
    ``manual_baseline_minutes``) always carry ``provenance=default``: they are
    editable assumptions, never measurements.
    """
    payload: dict[str, Any] = {}
    for name, field in ForecastInputs.model_fields.items():
        if name in _BENCHMARK_FIELDS:
            continue
        passed = cli_kwargs.get(name)
        if passed is None:
            value: Any = field.get_default(call_default_factory=True)
            registry.record(name, value, Provenance.default, "engine default")
        else:
            value = passed
            registry.record(name, value, Provenance.flag, "set on the command line")
        payload[name] = value

    benchmarks: dict[str, Any] = json.loads(benchmarks_path.read_text(encoding="utf-8"))
    workflows: dict[str, Any] = benchmarks.get("workflows", {})
    runs_per_user: dict[str, float] = {}
    manual_baselines: dict[str, float] = {}
    for workflow in sorted(workflows):
        config: dict[str, Any] = workflows[workflow]
        rate = config.get("runs_per_user_per_month")
        if rate is not None:
            runs_per_user[workflow] = float(rate)
            registry.record(
                f"runs_per_user_per_month.{workflow}",
                float(rate),
                Provenance.default,
                f"from {benchmarks_path.name}",
            )
        baseline = config.get("manual_baseline_minutes")
        if baseline is not None:
            manual_baselines[workflow] = float(baseline)
            registry.record(
                f"manual_baseline_minutes.{workflow}",
                float(baseline),
                Provenance.default,
                f"illustrative benchmark from {benchmarks_path.name}",
            )

    payload["runs_per_user_per_month"] = runs_per_user
    payload["manual_baseline_minutes"] = manual_baselines
    return ForecastInputs.model_validate(payload)


def runs_rate_for(inputs: ForecastInputs, workflow: str, registry: AssumptionRegistry) -> float:
    """R_w for a workflow, falling back to the documented industry-neutral default."""
    rate = inputs.runs_per_user_per_month.get(workflow)
    if rate is not None:
        return rate
    registry.record(
        f"runs_per_user_per_month.{workflow}",
        DEFAULT_RUNS_PER_USER_PER_MONTH,
        Provenance.default,
        "workflow absent from benchmarks config; industry-neutral default applied",
    )
    return DEFAULT_RUNS_PER_USER_PER_MONTH
