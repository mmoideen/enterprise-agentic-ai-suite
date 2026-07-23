"""Capacity and rate-limit analysis — PRD §6.3 production block.

Peak demand λ_peak is derived from the analysis-month run volume compressed
into working hours and multiplied by a burst factor; per-minute requirements
follow from the measured per-run profile; tiers are checked per dimension.
Concurrency comes from Little's law (L = λ·D̄).
"""

import json
import math
from pathlib import Path

from pydantic import BaseModel

from forecast.inputs import AssumptionRegistry, ForecastInputs, Provenance, runs_rate_for
from telemetry.stats import WorkflowProfile

_DIMENSIONS = ("rpm", "itpm", "otpm")


class TierLimit(BaseModel):
    """One API tier's per-minute limits."""

    tier: str
    rpm: float
    itpm: float
    otpm: float


class TierTable(BaseModel):
    """Dated rate-limit tier table (same ``as_of`` contract as pricing)."""

    as_of: str
    source: str
    tiers: list[TierLimit]


def load_tier_table(path: Path) -> TierTable:
    """Load and validate a tier table, rejecting undated or empty ones."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not data.get("as_of"):
        raise ValueError("rate-limit tier table missing required as_of date")
    table = TierTable.model_validate(data)
    if not table.tiers:
        # Fail here with a named error; downstream tier selection would
        # otherwise die on an inscrutable "min() iterable argument is empty".
        raise ValueError("rate-limit tier table has no tiers")
    return table


class TierFit(BaseModel):
    """How one tier's limits compare against the projected requirements."""

    tier: str
    rpm: float
    itpm: float
    otpm: float
    fits: bool
    binding_dimension: str | None
    headroom: float | None


class CapacityReport(BaseModel):
    """Rate-limit requirements, tier selection, and concurrency sizing."""

    analysis_month: int
    lambda_peak_runs_per_min: float
    rpm_required: float
    itpm_required: float
    otpm_required: float
    tier_fits: list[TierFit]
    selected_tier: str | None
    bottleneck_dimension: str
    concurrent_runs_littles_law: float
    recommended_pool_size: int


def build_capacity(
    profiles: list[WorkflowProfile],
    inputs: ForecastInputs,
    tier_table: TierTable,
    registry: AssumptionRegistry,
) -> CapacityReport:
    """Compute the PRD §6.3 capacity block at the largest requested seat tier."""
    from forecast.engine import monthly_runs, volume_weighted_mean

    if not profiles:
        raise ValueError("no workflow profiles for capacity analysis")

    seats = max(inputs.seats)
    registry.record(
        "capacity_seats",
        seats,
        Provenance.default,
        "capacity analyzed at the largest requested seat tier (worst case)",
    )
    registry.record(
        "itpm_accounting",
        "prompt tokens include cache reads",
        Provenance.default,
        "cache reads counted toward ITPM conservatively; provider limits may discount cached reads",
    )

    volumes = [
        (
            profile,
            monthly_runs(
                seats,
                runs_rate_for(inputs, profile.workflow, registry),
                inputs.growth,
                inputs.analysis_month,
            ),
        )
        for profile in profiles
    ]
    total_runs = sum(runs for _, runs in volumes)
    peak_minutes = inputs.workdays_per_month * inputs.peak_hours_per_day * 60
    lambda_peak = total_runs / peak_minutes * inputs.burst_factor

    q_bar = volume_weighted_mean([(runs, p.mean_api_requests) for p, runs in volumes])
    p_bar = volume_weighted_mean([(runs, p.mean_prompt_tokens) for p, runs in volumes])
    o_bar = volume_weighted_mean([(runs, p.mean_output_tokens) for p, runs in volumes])
    d_bar = volume_weighted_mean([(runs, p.mean_duration_minutes) for p, runs in volumes])

    required = {
        "rpm": lambda_peak * q_bar,
        "itpm": lambda_peak * p_bar,
        "otpm": lambda_peak * o_bar,
    }

    tier_fits: list[TierFit] = []
    worst_ratios: dict[str, float] = {}
    # Scan tiers sorted by capacity so "lowest fitting tier" selection (and
    # the headroom/bottleneck read off it) is independent of config-file order.
    for tier in sorted(tier_table.tiers, key=lambda t: (t.rpm, t.itpm, t.otpm)):
        limits = {"rpm": tier.rpm, "itpm": tier.itpm, "otpm": tier.otpm}
        ratios = {
            dim: (required[dim] / limits[dim] if limits[dim] > 0 else math.inf)
            for dim in _DIMENSIONS
        }
        binding = max(_DIMENSIONS, key=ratios.__getitem__)
        worst_ratios[tier.tier] = ratios[binding]
        fits = all(required[dim] <= limits[dim] for dim in _DIMENSIONS)
        constrained = [dim for dim in _DIMENSIONS if required[dim] > 0]
        headroom = (
            min(limits[dim] / required[dim] for dim in constrained)
            if fits and constrained
            else None
        )
        tier_fits.append(
            TierFit(
                tier=tier.tier,
                rpm=tier.rpm,
                itpm=tier.itpm,
                otpm=tier.otpm,
                fits=fits,
                binding_dimension=binding,
                headroom=headroom,
            )
        )

    selected = next((fit.tier for fit in tier_fits if fit.fits), None)
    if selected is None:
        registry.record(
            "selected_tier",
            "custom/enterprise tier required",
            Provenance.flag,
            "no configured tier satisfies all three per-minute requirements",
        )
        reference = min(tier_fits, key=lambda fit: worst_ratios[fit.tier])
    else:
        reference = next(fit for fit in tier_fits if fit.tier == selected)
    bottleneck = reference.binding_dimension or _DIMENSIONS[0]

    concurrent = lambda_peak * d_bar
    pool = math.ceil(inputs.concurrency_safety * concurrent)

    return CapacityReport(
        analysis_month=inputs.analysis_month,
        lambda_peak_runs_per_min=lambda_peak,
        rpm_required=required["rpm"],
        itpm_required=required["itpm"],
        otpm_required=required["otpm"],
        tier_fits=tier_fits,
        selected_tier=selected,
        bottleneck_dimension=bottleneck,
        concurrent_runs_littles_law=concurrent,
        recommended_pool_size=pool,
    )
