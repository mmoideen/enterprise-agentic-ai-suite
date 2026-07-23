"""Root CLI for the Enterprise Agentic AI Platform Suite.

Subcommands are registered by their owning modules as they land:
  serve-mcp, mint-token   -> Module 1 / foundations
  demo, approve, deny,
  status, dashboard       -> Module 2
  forecast                -> Module 3
"""

import typer

from cli import forecast, mint_token, serve, workflow

app = typer.Typer(
    name="suite",
    help="Enterprise Agentic AI Platform Suite — governed MCP, A2A orchestration, cost forecasting.",
    no_args_is_help=True,
)


@app.command()
def version() -> None:
    """Print the suite version."""
    from importlib.metadata import version as pkg_version

    typer.echo(pkg_version("enterprise-agentic-ai-suite"))


mint_token.register(app)
serve.register(app)
workflow.register(app)
forecast.register(app)
