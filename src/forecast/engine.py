"""Forecast math — PRD §6.3, implemented exactly.

Per-run cost under a cache scenario ``h``::

    w(h)   = 0 if h == 0 else min(w_frac, 1 - h)
    U(h)   = (1 - h - w(h)) * P_w                    # billed uncached input
    c_w(h) = [U(h)*p_in + h*P_w*p_read + w(h)*P_w*p_write + O_w*p_out] / 1e6

Volume and spend::

    N_w(m)    = S * R_w * (1+g)^((m-1)/12)
    cost(m,h) = sum_w N_w(m) * c_w(h)

Money is ``Decimal`` end-to-end (token quantities cross over via
``Decimal(str(...))`` to avoid binary-float representation artifacts); floats
are used only for fractions and rates. Nothing here reads the clock — the
caller stamps timestamps at the CLI layer.
"""

from collections.abc import Sequence
from decimal import Decimal

from pydantic import BaseModel

from forecast.capacity import CapacityReport
from forecast.inputs import (
    Assumption,
    AssumptionRegistry,
    CacheScenario,
    ForecastInputs,
    Provenance,
    runs_rate_for,
)
from forecast.pricing import ModelPricing, PricingTable, price_for
from telemetry.stats import WorkflowProfile

_MTOK = Decimal(1_000_000)
_ZERO = Decimal(0)


def cache_scenario_h(scenario: CacheScenario, profile: WorkflowProfile, h_opt: float) -> float:
    """Cache-hit fraction for a scenario: 0, the measured rate, or the target."""
    if scenario == "zero":
        return 0.0
    if scenario == "measured":
        return profile.cache_hit_fraction
    return h_opt


def per_run_cost(profile: WorkflowProfile, pricing: ModelPricing, h: float) -> Decimal:
    """c_w(h) — expected dollars for one run of the workflow at cache-hit rate ``h``.

    The cache-write fraction is clamped to ``1 - h`` so hit + write never
    exceeds the prompt; at ``h == 0`` caching is off entirely, so writes are
    zero too. Full precision is kept internally — quantize to cents only at
    presentation.
    """
    w = 0.0 if h == 0.0 else min(profile.cache_write_fraction, 1.0 - h)
    uncached = max(0.0, 1.0 - h - w)
    p_w = profile.mean_prompt_tokens
    return (
        Decimal(str(uncached * p_w)) * pricing.input
        + Decimal(str(h * p_w)) * pricing.cache_read
        + Decimal(str(w * p_w)) * pricing.cache_write_5m
        + Decimal(str(profile.mean_output_tokens)) * pricing.output
    ) / _MTOK


def monthly_runs(seats: int, runs_per_user_per_month: float, growth: float, month: int) -> float:
    """N_w(m) = S * R_w * (1+g)^((m-1)/12) — YoY growth compounded monthly."""
    return seats * runs_per_user_per_month * (1.0 + growth) ** ((month - 1) / 12)


def volume_weighted_mean(pairs: Sequence[tuple[float, float]]) -> float:
    """Mean of (weight, value) pairs; exact passthrough for a single pair."""
    if len(pairs) == 1:
        return pairs[0][1]
    total = sum(weight for weight, _ in pairs)
    if total == 0.0:
        return 0.0
    return sum(weight * value for weight, value in pairs) / total


class ScenarioSeries(BaseModel):
    """Monthly spend under one cache scenario, for one seat tier."""

    scenario: CacheScenario
    h: float
    monthly_cost: list[Decimal]
    year1_total: Decimal
    horizon_total: Decimal
    cost_per_process: Decimal


class WorkflowVolume(BaseModel):
    """Run and token volume for one workflow at month 1 and the analysis month."""

    workflow: str
    runs_month1: float
    runs_analysis_month: float
    tokens_month1: float
    tokens_analysis_month: float


class SeatForecast(BaseModel):
    """All scenario series and volumes for one seat tier."""

    seats: int
    per_workflow: list[WorkflowVolume]
    series: list[ScenarioSeries]
    cache_savings_month12: Decimal


class ForecastResult(BaseModel):
    """Complete forecast: inputs, measured profiles, spend, capacity, provenance."""

    generated_note: str
    inputs: ForecastInputs
    profiles: list[WorkflowProfile]
    seat_forecasts: list[SeatForecast]
    capacity: CapacityReport | None = None
    assumptions: list[Assumption]
    pricing_snapshot: PricingTable


def _record_profile_measurements(
    profiles: Sequence[WorkflowProfile], registry: AssumptionRegistry
) -> None:
    for profile in profiles:
        note = f"from {profile.runs_count} runs"
        workflow = profile.workflow
        registry.record(f"P_w.{workflow}", profile.mean_prompt_tokens, Provenance.measured, note)
        registry.record(f"O_w.{workflow}", profile.mean_output_tokens, Provenance.measured, note)
        registry.record(f"q_w.{workflow}", profile.mean_api_requests, Provenance.measured, note)
        registry.record(f"h_meas.{workflow}", profile.cache_hit_fraction, Provenance.measured, note)
        registry.record(
            f"w_frac.{workflow}", profile.cache_write_fraction, Provenance.measured, note
        )
        registry.record(f"D_w.{workflow}", profile.mean_duration_minutes, Provenance.measured, note)


def _pricing_for_profile(
    profile: WorkflowProfile, pricing_table: PricingTable, registry: AssumptionRegistry
) -> tuple[str, ModelPricing]:
    if not profile.models:
        raise ValueError(
            f"workflow '{profile.workflow}' has no recorded model in its agent turns; "
            "cannot price it — record at least one run with agent_turn events"
        )
    model = profile.models[0]
    if len(profile.models) > 1:
        registry.record(
            f"pricing_model.{profile.workflow}",
            model,
            Provenance.default,
            f"workflow recorded multiple models ({', '.join(profile.models)}); "
            "priced with the first in sorted order",
        )
    return model, price_for(pricing_table, model)


def build_forecast(
    profiles: list[WorkflowProfile],
    pricing_table: PricingTable,
    inputs: ForecastInputs,
    registry: AssumptionRegistry,
    capacity: CapacityReport | None = None,
) -> ForecastResult:
    """Assemble the full forecast from measured profiles and resolved inputs.

    Multi-workflow corpora are summed month by month, each workflow priced by
    its own observed model. ``capacity`` is computed separately (production
    mode) and passed in so this function stays pure spend math.
    """
    if not profiles:
        raise ValueError("no workflow profiles to forecast — parse at least one recorded run")

    _record_profile_measurements(profiles, registry)
    priced = [
        (profile, *_pricing_for_profile(profile, pricing_table, registry)) for profile in profiles
    ]
    rates = {
        profile.workflow: runs_rate_for(inputs, profile.workflow, registry)
        for profile, _, _ in priced
    }

    seat_forecasts: list[SeatForecast] = []
    for seats in inputs.seats:
        per_workflow: list[WorkflowVolume] = []
        for profile, _, _ in priced:
            rate = rates[profile.workflow]
            runs_month1 = monthly_runs(seats, rate, inputs.growth, 1)
            runs_analysis = monthly_runs(seats, rate, inputs.growth, inputs.analysis_month)
            tokens_per_run = profile.mean_prompt_tokens + profile.mean_output_tokens
            per_workflow.append(
                WorkflowVolume(
                    workflow=profile.workflow,
                    runs_month1=runs_month1,
                    runs_analysis_month=runs_analysis,
                    tokens_month1=runs_month1 * tokens_per_run,
                    tokens_analysis_month=runs_analysis * tokens_per_run,
                )
            )

        series: list[ScenarioSeries] = []
        for scenario in inputs.cache_scenarios:
            units = [
                (
                    profile,
                    per_run_cost(
                        profile, pricing, cache_scenario_h(scenario, profile, inputs.h_opt)
                    ),
                )
                for profile, _, pricing in priced
            ]
            h_values = [
                (
                    monthly_runs(seats, rates[profile.workflow], inputs.growth, 1),
                    cache_scenario_h(scenario, profile, inputs.h_opt),
                )
                for profile, _, _ in priced
            ]
            monthly_cost: list[Decimal] = []
            for month in range(1, inputs.horizon_months + 1):
                month_total = sum(
                    (
                        Decimal(
                            str(monthly_runs(seats, rates[profile.workflow], inputs.growth, month))
                        )
                        * unit
                        for profile, unit in units
                    ),
                    start=_ZERO,
                )
                monthly_cost.append(month_total)

            if len(units) == 1:
                cost_per_process = units[0][1]
            else:
                weight_total = sum(weight for weight, _ in h_values)
                if weight_total > 0:
                    cost_per_process = sum(
                        (
                            Decimal(
                                str(monthly_runs(seats, rates[profile.workflow], inputs.growth, 1))
                            )
                            * unit
                            for profile, unit in units
                        ),
                        start=_ZERO,
                    ) / Decimal(str(weight_total))
                else:
                    # Zero month-1 volume (e.g. --seats 0, or every benchmark
                    # run rate 0): the volume-weighted mean is 0/0, which
                    # Decimal raises on. Fall back to the unweighted mean unit
                    # cost — consistent with the single-workflow branch, which
                    # reports the raw unit cost regardless of volume.
                    cost_per_process = sum((unit for _, unit in units), start=_ZERO) / Decimal(
                        len(units)
                    )

            series.append(
                ScenarioSeries(
                    scenario=scenario,
                    h=volume_weighted_mean(h_values),
                    monthly_cost=monthly_cost,
                    year1_total=sum(monthly_cost[:12], start=_ZERO),
                    horizon_total=sum(monthly_cost, start=_ZERO),
                    cost_per_process=cost_per_process,
                )
            )

        savings = _ZERO
        for profile, _, pricing in priced:
            unit_zero = per_run_cost(profile, pricing, 0.0)
            unit_measured = per_run_cost(profile, pricing, profile.cache_hit_fraction)
            runs_month12 = Decimal(
                str(monthly_runs(seats, rates[profile.workflow], inputs.growth, 12))
            )
            savings += runs_month12 * unit_zero - runs_month12 * unit_measured

        seat_forecasts.append(
            SeatForecast(
                seats=seats,
                per_workflow=per_workflow,
                series=series,
                cache_savings_month12=savings,
            )
        )

    used_models = sorted({model for _, model, _ in priced})
    snapshot = PricingTable(
        as_of=pricing_table.as_of,
        source=pricing_table.source,
        models={model: pricing_table.models[model] for model in used_models},
    )
    total_runs = sum(profile.runs_count for profile in profiles)
    return ForecastResult(
        generated_note=(
            f"Derived offline from {total_runs} recorded run(s) across "
            f"{len(profiles)} workflow(s); every figure is provenance-tagged."
        ),
        inputs=inputs,
        profiles=list(profiles),
        seat_forecasts=seat_forecasts,
        capacity=capacity,
        assumptions=registry.as_list(),
        pricing_snapshot=snapshot,
    )
