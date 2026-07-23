"""Blueprint rendering + CLI smoke tests.

StrictUndefined is proven by rendering a full result in both modes — any
template reference to a missing field would raise ``UndefinedError``. The CLI
smoke runs the real ``forecast`` command offline against the authored
telemetry fixtures and the frozen pricing/tier fixtures.
"""

import json
from decimal import Decimal
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from cli import forecast as cli_forecast
from forecast.blueprint import money, pct, render_blueprint, write_outputs
from forecast.capacity import build_capacity, load_tier_table
from forecast.engine import ForecastResult, build_forecast
from forecast.inputs import AssumptionRegistry, resolve_inputs
from forecast.pricing import load_pricing
from telemetry.parser import parse_runs_root
from telemetry.stats import WorkflowProfile

REPO_ROOT = Path(__file__).parent.parent
FIXTURES = Path(__file__).parent / "fixtures"
TELEMETRY = FIXTURES / "telemetry"
PRICING_PATH = FIXTURES / "pricing_test.json"
TIERS_PATH = FIXTURES / "rate_limit_tiers_test.json"
TEMPLATE_DIR = REPO_ROOT / "templates"

DEFAULTED_INPUT_NAMES = (
    "growth",
    "horizon_months",
    "h_opt",
    "burst_factor",
    "workdays_per_month",
    "peak_hours_per_day",
    "analysis_month",
    "concurrency_safety",
    "runs_per_user_per_month",
)


def _write_benchmarks(path: Path) -> Path:
    path.write_text(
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
    return path


def _build_result(mode: str, benchmarks_path: Path) -> ForecastResult:
    profiles = WorkflowProfile.from_runs(parse_runs_root(TELEMETRY))
    registry = AssumptionRegistry()
    inputs = resolve_inputs({"mode": mode, "seats": [100, 10_000]}, benchmarks_path, registry)
    capacity = (
        build_capacity(profiles, inputs, load_tier_table(TIERS_PATH), registry)
        if mode == "production"
        else None
    )
    return build_forecast(profiles, load_pricing(PRICING_PATH), inputs, registry, capacity=capacity)


@pytest.fixture(scope="module")
def rendered(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    benchmarks = _write_benchmarks(tmp_path_factory.mktemp("cfg") / "benchmarks.json")
    return {
        mode: render_blueprint(_build_result(mode, benchmarks), TEMPLATE_DIR)
        for mode in ("sandbox", "production")
    }


def test_renders_without_undefined_in_both_modes(rendered: dict[str, str]) -> None:
    # StrictUndefined would have raised UndefinedError during the fixture
    # build if any template reference pointed at a missing field.
    assert rendered["sandbox"].startswith("# GSI Partner Blueprint")
    assert rendered["production"].startswith("# GSI Partner Blueprint")


def test_assumptions_table_lists_every_defaulted_input(rendered: dict[str, str]) -> None:
    for text in rendered.values():
        assert "## Assumptions appendix" in text
        for name in DEFAULTED_INPUT_NAMES:
            assert name in text, f"defaulted input '{name}' missing from assumptions appendix"
        # Provenance labels appear in the table.
        assert "default" in text
        assert "measured" in text


def test_sandbox_omits_capacity_section(rendered: dict[str, str]) -> None:
    assert "## Capacity & rate limits" in rendered["production"]
    assert "## Capacity & rate limits" not in rendered["sandbox"]
    assert "Little's law" in rendered["production"]
    assert "Little's law" not in rendered["sandbox"]


def test_money_formatting_and_tags_present(rendered: dict[str, str]) -> None:
    for text in rendered.values():
        assert "$" in text
        assert "[measured]" in text
        assert "[assumption" in text
    # Month-1 spend at 10,000 seats under measured caching: 20000 runs *
    # $0.054273750000000006 = $1,085.475... -> "$1,085.48" at cents precision.
    assert "$1,085.48" in rendered["production"]


def test_manual_baseline_section_present_only_with_benchmarks(
    rendered: dict[str, str], tmp_path: Path
) -> None:
    assert "manual baseline" in rendered["production"].lower()
    # Without manual_baseline_minutes in benchmarks the section is omitted.
    bare = tmp_path / "benchmarks_bare.json"
    bare.write_text(
        json.dumps({"workflows": {"headcount_approval": {"runs_per_user_per_month": 2.0}}}),
        encoding="utf-8",
    )
    text = render_blueprint(_build_result("sandbox", bare), TEMPLATE_DIR)
    assert "manual baseline" not in text.lower()


def test_disclaimer_footer_present(rendered: dict[str, str]) -> None:
    for text in rendered.values():
        assert "Independent portfolio project" in text
        assert "synthetic" in text
        assert "illustrative" in text


def test_money_helper_formats() -> None:
    assert money(Decimal("1234.555")) == "$1,234.56"
    assert money(Decimal("-1234.555")) == "-$1,234.56"
    assert money(0) == "$0.00"
    assert pct(0.38362760834670945) == "38.4%"


def test_write_outputs_produces_blueprint_and_json(tmp_path: Path) -> None:
    benchmarks = _write_benchmarks(tmp_path / "benchmarks.json")
    result = _build_result("production", benchmarks)
    blueprint_path, json_path = write_outputs(result, tmp_path / "out", TEMPLATE_DIR)
    assert blueprint_path.name == "blueprint.md"
    assert json_path.name == "forecast.json"
    parsed = json.loads(json_path.read_text(encoding="utf-8"))
    assert parsed["capacity"]["selected_tier"] == "tier2"


def _cli_app() -> typer.Typer:
    app = typer.Typer()

    @app.callback()
    def _root() -> None:
        """Test harness root so 'forecast' stays a named subcommand."""

    cli_forecast.register(app)
    return app


def test_cli_forecast_smoke_both_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(REPO_ROOT)  # template_dir default is repo-relative
    benchmarks = _write_benchmarks(tmp_path / "benchmarks.json")
    runner = CliRunner()
    app = _cli_app()
    for mode in ("sandbox", "production"):
        out_dir = tmp_path / f"out_{mode}"
        result = runner.invoke(
            app,
            [
                "forecast",
                "--runs",
                str(TELEMETRY),
                "--out",
                str(out_dir),
                "--pricing",
                str(PRICING_PATH),
                "--tiers",
                str(TIERS_PATH),
                "--benchmarks",
                str(benchmarks),
                "--mode",
                mode,
                "--seats",
                "100",
                "--seats",
                "10000",
            ],
        )
        assert result.exit_code == 0, result.output
        assert (out_dir / "blueprint.md").exists()
        payload = json.loads((out_dir / "forecast.json").read_text(encoding="utf-8"))
        year1 = payload["seat_forecasts"][0]["series"][0]["year1_total"]
        assert isinstance(year1, str)
        Decimal(year1)  # Decimal survived the JSON round-trip as a string
        if mode == "production":
            assert payload["capacity"]["selected_tier"] == "tier2"
        else:
            assert payload["capacity"] is None


def test_cli_forecast_errors_on_missing_runs(tmp_path: Path) -> None:
    runner = CliRunner()
    app = _cli_app()
    empty = tmp_path / "empty_runs"
    empty.mkdir()
    result = runner.invoke(app, ["forecast", "--runs", str(empty), "--out", str(tmp_path / "o")])
    assert result.exit_code == 1
    assert "no recorded runs" in result.output


def test_cli_forecast_errors_when_runs_is_a_file(tmp_path: Path) -> None:
    """Regression: ``--runs`` pointing at a file raised ``NotADirectoryError``
    with a full traceback; it must exit 1 with a one-line message."""
    runner = CliRunner()
    app = _cli_app()
    stray = tmp_path / "not_a_dir.txt"
    stray.write_text("hello", encoding="utf-8")
    result = runner.invoke(app, ["forecast", "--runs", str(stray), "--out", str(tmp_path / "o")])
    assert result.exit_code == 1
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "not a directory" in result.output


def test_cli_forecast_errors_on_unwritable_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: an unwritable ``--out`` raised ``PermissionError`` with a
    full traceback after all the math succeeded; it must exit 1 cleanly."""
    import os

    if os.geteuid() == 0:  # pragma: no cover - root ignores mode bits
        pytest.skip("permission bits are not enforced for root")
    monkeypatch.chdir(REPO_ROOT)  # template_dir default is repo-relative
    benchmarks = _write_benchmarks(tmp_path / "benchmarks.json")
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o555)
    try:
        runner = CliRunner()
        app = _cli_app()
        result = runner.invoke(
            app,
            [
                "forecast",
                "--runs",
                str(TELEMETRY),
                "--out",
                str(locked / "sub"),
                "--pricing",
                str(PRICING_PATH),
                "--tiers",
                str(TIERS_PATH),
                "--benchmarks",
                str(benchmarks),
            ],
        )
        assert result.exit_code == 1
        assert result.exception is None or isinstance(result.exception, SystemExit)
        assert "cannot write forecast outputs" in result.output
    finally:
        locked.chmod(0o755)
