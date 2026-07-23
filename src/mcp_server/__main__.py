"""``python -m mcp_server`` — boot the governed HTTP server for subprocess use.

The live orchestrator (``orchestrator.live_server.running_mcp_server``) spawns
this module with ``PORT`` / ``HOST`` env overrides and, per run, a
``TELEMETRY_DIR`` pointing at the run directory so the audit trail and commit
ledger land next to the run's agent telemetry.
"""

import os

import uvicorn

from core.config import get_settings
from mcp_server.server import build_http_app


def main() -> None:
    """Run the streamable-HTTP app; ``PORT``/``HOST`` env beat settings."""
    settings = get_settings()
    port = int(os.environ.get("PORT", str(settings.mcp_port)))
    host = os.environ.get("HOST", settings.mcp_host)
    uvicorn.run(build_http_app(), host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
