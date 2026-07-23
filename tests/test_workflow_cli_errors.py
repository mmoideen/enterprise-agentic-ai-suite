"""Workflow CLI error-boundary tests: bad on-disk run data must exit cleanly.

Regression coverage for the ``_run`` boundary in ``cli.workflow``: a corrupt
``state.json`` (or ``approval.json``) used to escape as a raw pydantic
``ValidationError`` traceback; it must exit 1 with a one-line message.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from cli.main import app
from core.config import get_settings


@pytest.fixture
def runs_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "runs"
    root.mkdir()
    monkeypatch.setenv("TELEMETRY_DIR", str(root))
    get_settings.cache_clear()
    yield root
    get_settings.cache_clear()


def test_status_on_missing_run_is_clean_error(runs_root: Path) -> None:
    result = CliRunner().invoke(app, ["status", "run_nope"])
    assert result.exit_code == 1
    assert "no run found with id 'run_nope'" in result.stderr
    assert "Traceback" not in result.output + result.stderr


def test_status_on_corrupt_state_is_clean_error(runs_root: Path) -> None:
    run_dir = runs_root / "run_corrupt"
    run_dir.mkdir()
    (run_dir / "state.json").write_text('{"run_id": "run_corrupt", "phase": ', encoding="utf-8")
    result = CliRunner().invoke(app, ["status", "run_corrupt"])
    assert result.exit_code == 1
    assert "run data on disk is invalid" in result.stderr
    assert "Traceback" not in result.output + result.stderr


def test_deny_on_corrupt_state_is_clean_error(runs_root: Path) -> None:
    run_dir = runs_root / "run_corrupt"
    run_dir.mkdir()
    (run_dir / "state.json").write_text('{"phase": "no_such_phase"}', encoding="utf-8")
    result = CliRunner().invoke(app, ["deny", "run_corrupt", "--reason", "nope"])
    assert result.exit_code == 1
    assert "run data on disk is invalid" in result.stderr
    assert "Traceback" not in result.output + result.stderr
