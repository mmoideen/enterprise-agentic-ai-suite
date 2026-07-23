"""Golden forecast-math tests: hand-computed literals over the authored fixtures.

Frozen inputs (never the live ``config/``):
- ``tests/fixtures/telemetry`` — run_alpha + run_beta (sums spelled out in
  tests/test_stats.py); the derived workflow profile is re-anchored below.
- ``tests/fixtures/pricing_test.json`` — sonnet: input 3.00, output 15.00,
  cache_write_5m 3.75, cache_read 0.30 ($/MTok).
- ``tests/fixtures/rate_limit_tiers_test.json`` — tier1 50/30000/8000,
  tier2 1000/450000/90000, tier3 2000/800000/160000, tier4 4000/2000000/400000.

Measured profile arithmetic (PRD §6.2), from the fixture events:
    P_w   = (15850 + 15300) / 2            = 15575.0 prompt tokens/run
    O_w   = (1570 + 1470) / 2              = 1520.0 output tokens/run
    q_w   = (8 + 8) / 2                    = 8.0 API requests/run
    h     = (6050 + 5900) / 31150          = 11950/31150 = 239/623 ≈ 0.3836276
    w     = (1200 + 1150) / 31150          =  2350/31150 =  47/623 ≈ 0.0754414
    D_w   = (20700/60000 + 19300/60000)/2  = 40000 ms / 2 runs = 1/3 minute

The prompt mean 15575 = 623 * 25, so the rational token split under measured
caching is exact: uncached 337*25 = 8425, cache-read 239*25 = 5975,
cache-write 47*25 = 1175. Float carries the uncached product as
8425.000000000002 — that artifact is asserted exactly, and the cents-level
value is asserted against the by-hand rational result.
"""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from forecast.capacity import TierLimit, TierTable, build_capacity, load_tier_table
from forecast.engine import build_forecast, cache_scenario_h, monthly_runs, per_run_cost
from forecast.inputs import AssumptionRegistry, ForecastInputs, Provenance, resolve_inputs
from forecast.pricing import ModelPricing, load_pricing, price_for
from telemetry.parser import parse_runs_root
from telemetry.stats import WorkflowProfile

FIXTURES = Path(__file__).parent / "fixtures"
TELEMETRY = FIXTURES / "telemetry"
PRICING_PATH = FIXTURES / "pricing_test.json"
TIERS_PATH = FIXTURES / "rate_limit_tiers_test.json"

TOTAL_PROMPT = 15850 + 15300  # 31150
P_W = (15850 + 15300) / 2  # 15575.0
O_W = (1570 + 1470) / 2  # 1520.0
Q_W = (8 + 8) / 2  # 8.0
H_MEAS = (6050 + 5900) / TOTAL_PROMPT  # 239/623
W_FRAC = (1200 + 1150) / TOTAL_PROMPT  # 47/623
D_W = (20700 / 60_000 + 19300 / 60_000) / 2  # 1/3 minute

# per_run_cost goldens (derivations in the tests below).
ZERO_UNIT = Decimal("0.069525")
MEASURED_UNIT = Decimal("0.054273750000000006")
OPTIMIZED_UNIT = Decimal("0.0346616250000000015")


@pytest.fixture(scope="module")
def profile() -> WorkflowProfile:
    (workflow_profile,) = WorkflowProfile.from_runs(parse_runs_root(TELEMETRY))
    return workflow_profile


@pytest.fixture(scope="module")
def sonnet() -> ModelPricing:
    return price_for(load_pricing(PRICING_PATH), "claude-sonnet-4-5")


def test_profile_matches_fixture_arithmetic(profile: WorkflowProfile) -> None:
    assert profile.workflow == "headcount_approval"
    assert profile.runs_count == 2
    assert profile.mean_prompt_tokens == P_W == 15575.0
    assert profile.mean_output_tokens == O_W == 1520.0
    assert profile.mean_api_requests == Q_W == 8.0
    assert profile.cache_hit_fraction == H_MEAS
    assert profile.cache_write_fraction == W_FRAC
    assert profile.mean_duration_minutes == D_W
    assert profile.models == ["claude-sonnet-4-5"]


def test_cache_scenario_h(profile: WorkflowProfile) -> None:
    assert cache_scenario_h("zero", profile, 0.85) == 0.0
    assert cache_scenario_h("measured", profile, 0.85) == H_MEAS
    assert cache_scenario_h("optimized", profile, 0.85) == 0.85


def test_per_run_cost_zero_cache(profile: WorkflowProfile, sonnet: ModelPricing) -> None:
    # h=0 disables caching entirely (w forced to 0): everything bills as input.
    # c = (15575*3.00 + 1520*15.00)/1e6 = (46725 + 22800)/1e6 = $0.069525
    expected = (
        Decimal("15575.0") * Decimal("3.0") + Decimal("1520.0") * Decimal("15.0")
    ) / Decimal(1_000_000)
    assert per_run_cost(profile, sonnet, 0.0) == expected == ZERO_UNIT


def test_per_run_cost_measured_cache(profile: WorkflowProfile, sonnet: ModelPricing) -> None:
    # The clamp w = min(w_frac, 1-h) does NOT engage with the fixture numbers:
    # w_frac = 47/623 ≈ 0.0754 < 1 - h = 384/623 ≈ 0.6163, so w == w_frac.
    assert W_FRAC < 1.0 - H_MEAS
    assert min(W_FRAC, 1.0 - H_MEAS) == W_FRAC
    # Exact rational split of P_w = 623*25: uncached 337*25 = 8425,
    # cache-read 239*25 = 5975, cache-write 47*25 = 1175. Float computes the
    # uncached product as 8425.000000000002; dollars term by term:
    #   8425.000000000002 * 3.00 = 25275.000000000006
    #   5975              * 0.30 =  1792.50
    #   1175              * 3.75 =  4406.25
    #   1520              * 15.00 = 22800
    #   total 54273.750000000006 / 1e6 = $0.054273750000000006
    expected = (
        Decimal("8425.000000000002") * Decimal("3.0")
        + Decimal("5975.0") * Decimal("0.3")
        + Decimal("1175.0") * Decimal("3.75")
        + Decimal("1520.0") * Decimal("15.0")
    ) / Decimal(1_000_000)
    unit = per_run_cost(profile, sonnet, H_MEAS)
    assert unit == expected == MEASURED_UNIT
    # The by-hand rational value is exactly $0.05427375; the engine's extra
    # 6e-18 is the float artifact of the uncached fraction, quantized away at
    # any presentation precision.
    assert unit.quantize(Decimal("0.00000001")) == Decimal("0.05427375")


def test_per_run_cost_optimized_cache(profile: WorkflowProfile, sonnet: ModelPricing) -> None:
    # h = 0.85: w = min(47/623, 0.15) still equals w_frac (no clamp).
    # uncached = 1 - 0.85 - 47/623 = 46.45/623 -> * 15575 = 46.45*25 = 1161.25
    # (float: 1161.2500000000005); h*P = 13238.75; w*P = 1175.
    #   1161.2500000000005 * 3.00 = 3483.7500000000015
    #   13238.75           * 0.30 = 3971.625
    #   1175               * 3.75 = 4406.25
    #   1520               * 15.00 = 22800
    #   total 34661.6250000000015 / 1e6 = $0.0346616250000000015
    assert min(W_FRAC, 1.0 - 0.85) == W_FRAC
    expected = (
        Decimal("1161.2500000000005") * Decimal("3.0")
        + Decimal("13238.75") * Decimal("0.3")
        + Decimal("1175.0") * Decimal("3.75")
        + Decimal("1520.0") * Decimal("15.0")
    ) / Decimal(1_000_000)
    assert per_run_cost(profile, sonnet, 0.85) == expected == OPTIMIZED_UNIT


def test_per_run_cost_clamp_engages_when_writes_exceed_room(sonnet: ModelPricing) -> None:
    # Synthetic profile where w_frac = 0.5 > 1 - h = 0.25: the clamp engages,
    # w = 0.25 and the uncached share collapses to exactly 0 (0.75 and 0.25
    # are exact binary fractions).
    synthetic = WorkflowProfile(
        workflow="synthetic",
        runs_count=1,
        mean_prompt_tokens=1_000_000.0,
        mean_output_tokens=0.0,
        mean_api_requests=1.0,
        cache_hit_fraction=0.0,
        cache_write_fraction=0.5,
        mean_duration_minutes=1.0,
        mean_cost_usd=0.0,
        models=["claude-sonnet-4-5"],
    )
    # c = (0*3.00 + 750000*0.30 + 250000*3.75 + 0)/1e6 = (225000 + 937500)/1e6
    assert per_run_cost(synthetic, sonnet, 0.75) == Decimal("1.1625")
    # And at h=0 the same profile writes nothing: c = 1e6 * 3.00 / 1e6.
    assert per_run_cost(synthetic, sonnet, 0.0) == Decimal("3.0")


def test_monthly_runs_growth_curve() -> None:
    # N(m) = S * R * 1.3^((m-1)/12): month 1 has no growth; month 13 is one
    # full year out, so exactly one 30% compounding step.
    assert monthly_runs(10_000, 2.0, 0.30, 1) == 20_000.0
    assert monthly_runs(10_000, 2.0, 0.30, 13) == pytest.approx(10_000 * 2.0 * 1.3, abs=1e-9)
    assert monthly_runs(10_000, 2.0, 0.30, 12) == pytest.approx(
        10_000 * 2.0 * 1.3 ** (11 / 12), abs=1e-9
    )


def test_scenario_series_golden(profile: WorkflowProfile) -> None:
    registry = AssumptionRegistry()
    inputs = ForecastInputs(seats=[10_000])  # defaults: growth 0.30, horizon 36, all scenarios
    result = build_forecast([profile], load_pricing(PRICING_PATH), inputs, registry)

    (seat_forecast,) = result.seat_forecasts
    assert seat_forecast.seats == 10_000
    zero, measured, optimized = seat_forecast.series
    assert [series.scenario for series in seat_forecast.series] == ["zero", "measured", "optimized"]
    assert zero.h == 0.0
    assert measured.h == H_MEAS
    assert optimized.h == 0.85

    assert zero.cost_per_process == ZERO_UNIT
    assert measured.cost_per_process == MEASURED_UNIT
    assert optimized.cost_per_process == OPTIMIZED_UNIT

    # Month 1 = S*R runs * unit cost; month 13 (index 12) = S*R*1.3 * unit cost.
    assert len(measured.monthly_cost) == 36
    assert measured.monthly_cost[0] == Decimal("20000.0") * MEASURED_UNIT
    assert measured.monthly_cost[12] == Decimal("26000.0") * MEASURED_UNIT
    assert zero.monthly_cost[0] == Decimal("20000.0") * ZERO_UNIT

    # Year-1 total is the explicit sum over months 1..12 of N(m) * unit cost —
    # spelled out here from the formula, not read back from the engine.
    expected_year1 = sum(
        (
            Decimal(str(10_000 * 2.0 * 1.3 ** ((month - 1) / 12))) * MEASURED_UNIT
            for month in range(1, 13)
        ),
        start=Decimal(0),
    )
    assert measured.year1_total == expected_year1
    assert measured.horizon_total == sum(measured.monthly_cost, start=Decimal(0))

    # Month-12 cache savings: N(12) * (zero unit - measured unit), N(12) =
    # 10000*2*1.3^(11/12) ≈ 25437.71.
    n12 = Decimal(str(10_000 * 2.0 * 1.3 ** (11 / 12)))
    assert seat_forecast.cache_savings_month12 == n12 * ZERO_UNIT - n12 * MEASURED_UNIT

    # Volumes: tokens/month = runs * (P_w + O_w).
    (volume,) = seat_forecast.per_workflow
    assert volume.runs_month1 == 20_000.0
    assert volume.tokens_month1 == 20_000.0 * (15575.0 + 1520.0)

    # Measured profile quantities land in the registry with run-count notes.
    by_name = {assumption.name: assumption for assumption in result.assumptions}
    assert by_name["P_w.headcount_approval"].provenance is Provenance.measured
    assert by_name["P_w.headcount_approval"].note == "from 2 runs"
    # The workflow is absent from runs_per_user_per_month, so the fallback 2.0
    # is recorded as a default assumption.
    fallback = by_name["runs_per_user_per_month.headcount_approval"]
    assert fallback.provenance is Provenance.default
    assert fallback.value == "2.0"


def test_capacity_golden(profile: WorkflowProfile) -> None:
    registry = AssumptionRegistry()
    inputs = ForecastInputs(seats=[10_000], mode="production")
    report = build_capacity([profile], inputs, load_tier_table(TIERS_PATH), registry)

    # λ_peak = N(12) / (21 workdays * 8 peak hours * 60 min) * burst 3
    #        = (10000*2*1.3^(11/12)) / 10080 * 3 ≈ 7.570748 runs/min
    lam = (10_000 * 2 * 1.3 ** (11 / 12)) / (21 * 8 * 60) * 3
    assert report.analysis_month == 12
    assert report.lambda_peak_runs_per_min == pytest.approx(lam, abs=1e-6)
    # Per-minute requirements scale λ by the measured per-run profile.
    assert report.rpm_required == pytest.approx(lam * 8.0, rel=1e-12)  # ≈ 60.57
    assert report.itpm_required == pytest.approx(lam * 15575.0, rel=1e-12)  # ≈ 117914.4
    assert report.otpm_required == pytest.approx(lam * 1520.0, rel=1e-12)  # ≈ 11507.5

    # Tier fit, from the frozen tier fixture:
    #   tier1 (50/30000/8000): fails every dimension (60.57>50, 117914>30000, 11508>8000)
    #   tier2 (1000/450000/90000): fits all three -> selected.
    assert report.rpm_required > 50
    assert report.itpm_required > 30_000
    assert report.otpm_required > 8_000
    assert report.rpm_required <= 1_000
    assert report.itpm_required <= 450_000
    assert report.otpm_required <= 90_000
    tier1, tier2, tier3, tier4 = report.tier_fits
    assert not tier1.fits and tier1.headroom is None
    assert tier2.fits and tier3.fits and tier4.fits
    assert report.selected_tier == "tier2"

    # Bottleneck = largest required/limit on the selected tier:
    # itpm 117914/450000 ≈ 0.262 > otpm 11508/90000 ≈ 0.128 > rpm 60.6/1000 ≈ 0.061.
    assert report.bottleneck_dimension == "itpm"
    assert tier2.binding_dimension == "itpm"
    assert tier2.headroom == pytest.approx(450_000 / (lam * 15575.0), rel=1e-9)

    # Little's law: L = λ * D̄ = λ/3 ≈ 2.52 concurrent runs; pool = ceil(1.5*L) = 4.
    assert report.concurrent_runs_littles_law == pytest.approx(lam * D_W, rel=1e-12)
    assert report.recommended_pool_size == 4


def test_capacity_no_fitting_tier_flags_custom(profile: WorkflowProfile) -> None:
    registry = AssumptionRegistry()
    inputs = ForecastInputs(seats=[10_000], mode="production")
    tiny = TierTable(
        as_of="2026-01-01",
        source="in-test",
        tiers=[TierLimit(tier="tiny", rpm=1, itpm=1, otpm=1)],
    )
    report = build_capacity([profile], inputs, tiny, registry)
    assert report.selected_tier is None
    assert report.bottleneck_dimension == "itpm"  # largest required/limit vs the 1-unit limits
    flagged = {a.name: a for a in registry.as_list()}["selected_tier"]
    assert flagged.provenance is Provenance.flag
    assert flagged.value == "custom/enterprise tier required"


def test_pricing_loader_rejects_missing_as_of(tmp_path: Path) -> None:
    absent = tmp_path / "no_as_of.json"
    absent.write_text(json.dumps({"source": "x", "models": {}}), encoding="utf-8")
    with pytest.raises(ValueError, match="missing required as_of"):
        load_pricing(absent)
    empty = tmp_path / "empty_as_of.json"
    empty.write_text(json.dumps({"as_of": "", "source": "x", "models": {}}), encoding="utf-8")
    with pytest.raises(ValueError, match="missing required as_of"):
        load_pricing(empty)


def test_tier_loader_rejects_missing_as_of(tmp_path: Path) -> None:
    absent = tmp_path / "tiers_no_as_of.json"
    absent.write_text(json.dumps({"source": "x", "tiers": []}), encoding="utf-8")
    with pytest.raises(ValueError, match="missing required as_of"):
        load_tier_table(absent)


def test_tier_loader_rejects_empty_tier_list(tmp_path: Path) -> None:
    """A dated table with ``"tiers": []`` used to pass loading and then die in
    tier selection with a bare "min() iterable argument is empty"."""
    empty = tmp_path / "tiers_empty.json"
    empty.write_text(
        json.dumps({"as_of": "2026-07-01", "source": "x", "tiers": []}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="no tiers"):
        load_tier_table(empty)


def test_build_forecast_zero_month1_volume_multi_workflow(profile: WorkflowProfile) -> None:
    """Regression: with >= 2 workflows and zero month-1 volume (``--seats 0``,
    or every benchmark run rate 0) the volume-weighted ``cost_per_process``
    was 0/0 and raised ``decimal.InvalidOperation`` (DivisionUndefined). It
    must fall back to the unweighted mean per-run cost instead."""
    second = profile.model_copy(update={"workflow": "expense_audit"})
    inputs = ForecastInputs(seats=[0], cache_scenarios=["zero"])
    result = build_forecast(
        [profile, second],
        load_pricing(PRICING_PATH),
        inputs,
        AssumptionRegistry(),
    )
    (seat_forecast,) = result.seat_forecasts
    (series,) = seat_forecast.series
    assert all(total == 0 for total in series.monthly_cost)
    # Both workflows share the same measured stats, so the unweighted mean
    # equals either one's zero-cache unit cost — the documented golden.
    assert series.cost_per_process == ZERO_UNIT


def test_price_for_unknown_model_lists_available() -> None:
    table = load_pricing(PRICING_PATH)
    with pytest.raises(ValueError) as excinfo:
        price_for(table, "claude-nonexistent-1")
    message = str(excinfo.value)
    assert "claude-nonexistent-1" in message
    assert "claude-sonnet-4-5" in message
    assert "config/model_pricing.json" in message


def test_build_forecast_unknown_model_raises_helpful_error(profile: WorkflowProfile) -> None:
    unpriced = profile.model_copy(update={"models": ["claude-unpriced-9"]})
    with pytest.raises(ValueError) as excinfo:
        build_forecast(
            [unpriced],
            load_pricing(PRICING_PATH),
            ForecastInputs(seats=[100]),
            AssumptionRegistry(),
        )
    message = str(excinfo.value)
    assert "claude-unpriced-9" in message
    assert "claude-sonnet-4-5" in message


def test_resolve_inputs_provenance(tmp_path: Path) -> None:
    benchmarks = tmp_path / "benchmarks.json"
    benchmarks.write_text(
        json.dumps(
            {
                "workflows": {
                    "headcount_approval": {
                        "runs_per_user_per_month": 2.0,
                        "manual_baseline_minutes": 270,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    registry = AssumptionRegistry()
    inputs = resolve_inputs({"seats": [500], "growth": 0.5}, benchmarks, registry)

    assert inputs.seats == [500]
    assert inputs.growth == 0.5
    assert inputs.horizon_months == 36
    assert inputs.runs_per_user_per_month == {"headcount_approval": 2.0}
    assert inputs.manual_baseline_minutes == {"headcount_approval": 270.0}

    by_name = {assumption.name: assumption for assumption in registry.as_list()}
    assert by_name["seats"].provenance is Provenance.flag
    assert by_name["growth"].provenance is Provenance.flag
    assert by_name["horizon_months"].provenance is Provenance.default
    assert by_name["h_opt"].provenance is Provenance.default
    assert by_name["runs_per_user_per_month.headcount_approval"].provenance is Provenance.default


def test_horizon_below_twelve_months_rejected() -> None:
    # year1_total always sums months 1..12, so a shorter horizon is invalid.
    with pytest.raises(ValueError, match="horizon_months must be >= 12"):
        ForecastInputs(seats=[100], horizon_months=6)


def test_registry_is_idempotent_and_sorted() -> None:
    registry = AssumptionRegistry()
    registry.record("b_name", 1, Provenance.default, "first")
    registry.record("a_name", 2, Provenance.default)
    registry.record("b_name", 3, Provenance.flag, "last write wins")
    entries = registry.as_list()
    assert [entry.name for entry in entries] == ["a_name", "b_name"]
    assert entries[1].value == "3"
    assert entries[1].provenance is Provenance.flag
