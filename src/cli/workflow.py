"""``suite`` workflow commands for Module 2: demo, approve, deny, status, dashboard."""

from collections.abc import Callable
from typing import Annotated

import typer
from pydantic import ValidationError

from orchestrator import main as runner


def _run(action: Callable[[], object]) -> None:
    """Execute ``action``, mapping workflow errors to a clean exit-1."""
    try:
        action()
    except RuntimeError as exc:
        typer.secho(f"error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    except ValidationError as exc:
        # A corrupt or schema-incompatible on-disk artifact (state.json,
        # approval.json) must not surface as a traceback.
        typer.secho(
            f"error: run data on disk is invalid ({exc.error_count()} validation error(s)); "
            "the run directory may be corrupted or from an incompatible version",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1) from exc


def register(app: typer.Typer) -> None:
    """Mount the Module 2 workflow commands on the root CLI."""

    @app.command()
    def demo(
        goal: Annotated[
            str,
            typer.Argument(
                help='Natural-language hiring goal, e.g. "Hire a Staff Engineer in Q3 for $190k".'
            ),
        ],
    ) -> None:
        """Run the headcount-approval workflow up to the human approval gate."""
        _run(lambda: runner.run_demo(goal))

    @app.command()
    def approve(
        run_id: Annotated[
            str, typer.Argument(help="Run id printed by `suite demo` (e.g. run_20260723_141530).")
        ],
        rationale: Annotated[
            str, typer.Option(help="Why the request is approved; recorded in the run's decision.")
        ] = "Approved via CLI",
    ) -> None:
        """Record a human approval for RUN_ID and resume it through the governed commit."""
        _run(lambda: runner.approve_run(run_id, rationale))

    @app.command()
    def deny(
        run_id: Annotated[str, typer.Argument(help="Run id printed by `suite demo`.")],
        reason: Annotated[
            str, typer.Option(help="Why the request is denied; recorded and shown on the run.")
        ],
    ) -> None:
        """Record a human denial for RUN_ID; the run ends failed with your reason."""
        _run(lambda: runner.deny_run(run_id, reason))

    @app.command()
    def status(
        run_id: Annotated[str, typer.Argument(help="Run id printed by `suite demo`.")],
    ) -> None:
        """Show phase, task state, specialist verdicts, and approval status for RUN_ID."""
        _run(lambda: runner.status_run(run_id))

    @app.command()
    def dashboard(
        run_id: Annotated[str, typer.Argument(help="Run id printed by `suite demo`.")],
    ) -> None:
        """Render the CXO value dashboard for RUN_ID (Rich console + dashboard.md)."""
        _run(lambda: runner.dashboard_run(run_id))
