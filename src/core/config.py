"""Runtime settings: env-first with `.env` support and demo-safe defaults.

Every field can be overridden via environment variables (case-insensitive
field names, e.g. ``JWT_SECRET``) or a repo-root ``.env`` file. Unknown
env entries are ignored so one ``.env`` can serve all processes.
"""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Process-wide configuration shared by the MCP server, agents, and CLI."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    jwt_secret: str = "dev-only-demo-secret-change-me-0123456789"
    jwt_issuer: str = "agentic-suite-dev"
    jwt_audience: str = "hcm-mcp"
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8765
    mcp_server_url: str = "http://127.0.0.1:8765/mcp"
    mcp_dev_token: str = ""
    telemetry_dir: Path = Path("runs")
    anthropic_api_key: str = ""


@lru_cache
def get_settings() -> Settings:
    """Cached accessor so every module shares a single ``Settings`` instance."""
    return Settings()
