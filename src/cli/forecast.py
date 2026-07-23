"""``suite forecast`` — Module 3 CLI: recorded telemetry → seat-scaled forecast.

Pure math lives in ``forecast.*``; this layer parses flags, resolves inputs
with provenance, stamps the generation time (the only clock read), writes the
blueprint + JSON outputs, and prints a Rich summary.
"""

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from forecast.blueprint import money, write_outputs
from forecast.capacity import build_capacity, load_tier_table
from forecast.engine import build_forecast
from forecast.inputs import ALL_CACHE_SCENARIOS, AssumptionRegistry, resolve_inputs
from forecast.pricing import load_pricing
from telemetry.context import now_ts
from telemetry.parser import parse_runs_root
from telemetry.stats import WorkflowProfile

_MODES = ("sandbox", "production")


def _parse_scenarios(raw: str) -> list[str]:
    scenarios = [item.strip() for item in raw.split(",") if item.strip()]
    invalid = [item for item in scenarios if item not in ALL_CACHE_SCENARIOS]
    if invalid or not scenarios:
        raise typer.BadParameter(
            f"invalid cache scenario(s): {', '.join(invalid) or '(empty)'}; "
            f"choose from {', '.join(ALL_CACHE_SCENARIOS)}"
        )
    return scenarios


def register(app: typer.Typer) -> None:
    """Mount the ``forecast`` command on the root CLI."""

    @app.command("forecast")
    def forecast(
        runs: Annotated[
            Path, typer.Option(help="Directory of recorded runs (telemetry-*.jsonl).")
        ] = Path("data/sample_runs"),
        seats: Annotated[
            list[int] | None,
            typer.Option("--seats", help="Seat tier to forecast; repeat for multiple tiers."),
        ] = None,
        growth: Annotated[
            float | None, typer.Option(help="YoY volume growth fraction (default 0.30).")
        ] = None,
        horizon: Annotated[
            int | None, typer.Option(help="Forecast horizon in months (default 36).")
        ] = None,
        cache_scenarios: Annotated[
            str | None,
            typer.Option(
                "--cache-scenarios",
                help="Comma-separated subset of zero,measured,optimized (default all).",
            ),
        ] = None,
        mode: Annotated[
            str | None,
            typer.Option(help="sandbox (spend only) or production (adds capacity analysis)."),
        ] = None,
        out: Annotated[
            Path, typer.Option(help="Output directory for blueprint.md + forecast.json.")
        ] = Path("runs/forecast"),
        pricing: Annotated[Path, typer.Option(help="Model pricing table JSON.")] = Path(
            "config/model_pricing.json"
        ),
        tiers: Annotated[Path, typer.Option(help="Rate-limit tier table JSON.")] = Path(
            "config/rate_limit_tiers.json"
        ),
        benchmarks: Annotated[
            Path, typer.Option(help="Benchmarks JSON (run rates, manual baselines).")
        ] = Path("config/benchmarks.json"),
    ) -> None:
        """Forecast token spend and capacity from recorded agent telemetry."""
        if mode is not None and mode not in _MODES:
            raise typer.BadParameter(f"invalid mode '{mode}'; choose sandbox or production")
        scenario_list = _parse_scenarios(cache_scenarios) if cache_scenarios is not None else None

        console = Console()
        try:
            records = parse_runs_root(runs)
        except FileNotFoundError:
            console.print(f"[red]runs directory not found: {runs}[/red]")
            raise typer.Exit(1) from None
        except NotADirectoryError:
            console.print(f"[red]runs path is not a directory: {runs}[/red]")
            raise typer.Exit(1) from None
        if not records:
            console.print(
                f"[red]no recorded runs found under {runs} "
                "(expected <run_dir>/telemetry-*.jsonl files)[/red]"
            )
            raise typer.Exit(1)

        profiles = WorkflowProfile.from_runs(records)
        registry = AssumptionRegistry()
        cli_kwargs: dict[str, object | None] = {
            "seats": seats or None,
            "growth": growth,
            "horizon_months": horizon,
            "cache_scenarios": scenario_list,
            "mode": mode,
        }
        try:
            inputs = resolve_inputs(cli_kwargs, benchmarks, registry)
            pricing_table = load_pricing(pricing)
            capacity = (
                build_capacity(profiles, inputs, load_tier_table(tiers), registry)
                if inputs.mode == "production"
                else None
            )
            result = build_forecast(profiles, pricing_table, inputs, registry, capacity=capacity)
        except (ValueError, FileNotFoundError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from None

        stamp = now_ts()
        result = result.model_copy(
            update={"generated_note": f"{result.generated_note} Generated {stamp}."}
        )
        try:
            blueprint_path, json_path = write_outputs(result, out)
        except OSError as exc:
            console.print(f"[red]cannot write forecast outputs to {out}: {exc}[/red]")
            raise typer.Exit(1) from None

        table = Table(title=f"Year-1 spend forecast ({len(records)} recorded runs)")
        table.add_column("Seats", justify="right")
        for scenario in inputs.cache_scenarios:
            table.add_column(f"year-1 {scenario}", justify="right")
        for seat_forecast in result.seat_forecasts:
            table.add_row(
                f"{seat_forecast.seats:,}",
                *(money(series.year1_total) for series in seat_forecast.series),
            )
        console.print(table)
        if result.capacity is not None:
            selected = result.capacity.selected_tier or "custom/enterprise tier required"
            console.print(
                f"Selected tier: [bold]{selected}[/bold] "
                f"(bottleneck: {result.capacity.bottleneck_dimension})"
            )
        console.print(f"Blueprint: {blueprint_path}")
        console.print(f"Forecast JSON: {json_path}")
