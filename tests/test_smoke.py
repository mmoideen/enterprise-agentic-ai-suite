"""W0 scaffold smoke test: the distribution installs and every package imports."""

import importlib

import pytest

PACKAGES = ["core", "telemetry", "mcp_server", "orchestrator", "reports", "forecast", "cli"]


@pytest.mark.parametrize("package", PACKAGES)
def test_package_imports(package: str) -> None:
    assert importlib.import_module(package) is not None


def test_cli_app_exists() -> None:
    from cli.main import app

    assert app.info.name == "suite"
