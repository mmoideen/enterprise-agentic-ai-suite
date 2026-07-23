"""``suite serve-mcp`` — run the governed MCP server (HTTP or stdio)."""

from enum import StrEnum
from typing import Annotated

import typer


class ServeTransport(StrEnum):
    """Supported transports for the governed server."""

    http = "http"
    stdio = "stdio"


def register(app: typer.Typer) -> None:
    """Mount the ``serve-mcp`` command on the root CLI."""

    @app.command("serve-mcp")
    def serve_mcp(
        host: Annotated[
            str | None, typer.Option(help="Bind host; defaults to settings (127.0.0.1).")
        ] = None,
        port: Annotated[
            int | None, typer.Option(help="Bind port; defaults to settings (8765).")
        ] = None,
        transport: Annotated[
            ServeTransport,
            typer.Option(case_sensitive=False, help="http (primary) or stdio (pinned identity)."),
        ] = ServeTransport.http,
    ) -> None:
        """Serve the governed MCP server over streamable HTTP or stdio."""
        from core.config import get_settings
        from mcp_server.server import build_http_app, run_stdio

        if transport is ServeTransport.stdio:
            run_stdio()
            return

        import uvicorn

        settings = get_settings()
        uvicorn.run(
            build_http_app(),
            host=host if host is not None else settings.mcp_host,
            port=port if port is not None else settings.mcp_port,
            log_level="info",
        )
