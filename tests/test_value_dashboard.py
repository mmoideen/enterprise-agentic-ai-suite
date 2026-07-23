"""Value-dashboard tests over a synthesized run dir built from the authored fixtures.

run_alpha agent-turn arithmetic (see tests/fixtures/telemetry/):
    cost   = 0.0174 + 0.0201 + 0.0182
    tool spans = 5, of which 1 deny_scope; redacted fields observed = {ssn}
    last pre-gate agent turn ts = 14:03:21.480Z; approval ts fixed at 14:10:00Z
"""

import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from orchestrator.hitl.gate import save_decision
from orchestrator.protocols.a2a_schema import ApprovalDecision, CommitReceipt, Task
from orchestrator.state import RunState, save_state
from reports.value_dashboard import build_dashboard, render

FIXTURE_RUN = Path(__file__).parent / "fixtures" / "telemetry" / "run_alpha"
BENCHMARKS = Path(__file__).resolve().parent.parent / "config" / "benchmarks.json"

ALPHA_COST_USD = 0.0174 + 0.0201 + 0.0182


@pytest.fixture
def synth_run(tmp_path: Path) -> Path:
    run_dir = tmp_path / "run_alpha"
    run_dir.mkdir()
    for src in FIXTURE_RUN.glob("*.jsonl"):
        shutil.copy(src, run_dir / src.name)
    state = RunState(
        run_id="run_alpha",
        trace_id="7f2c9a41d3e84b06a1c5f08e9b2d4a63",
        goal="Hire a Staff Engineer in Q3 for $190k",
        phase="done",
        task=Task(task_id="task_fixture", context_id="run_alpha", state="completed"),
        receipt=CommitReceipt(
            ledger_id="led_0001",
            position_request_id="POS-9001",
            committed_at=datetime(2026, 7, 23, 14, 10, 30, tzinfo=UTC),
        ),
    )
    save_state(run_dir, state)
    save_decision(
        run_dir,
        ApprovalDecision(
            approved=True,
            approver_sub="EMP-1001",
            approver_role="cxo",
            rationale="fits band and budget",
            ts=datetime(2026, 7, 23, 14, 10, 0, tzinfo=UTC),
        ),
    )
    return run_dir


def test_dashboard_tags_and_fixture_arithmetic(synth_run: Path) -> None:
    markdown = build_dashboard(synth_run, benchmarks_path=BENCHMARKS)

    assert "[measured]" in markdown
    assert "[assumption]" in markdown
    assert f"| Total cost | ${ALPHA_COST_USD:.4f} | [measured] |" in markdown
    assert "| Denials encountered | 1 | [measured] |" in markdown
    assert "| Distinct redacted fields observed | ssn | [measured] |" in markdown
    assert "faster than manual baseline" in markdown
    assert "| Human approval wait |" in markdown
    assert (synth_run / "dashboard.md").read_text(encoding="utf-8") == markdown


def test_dashboard_per_agent_rows_match_fixture(synth_run: Path) -> None:
    markdown = build_dashboard(synth_run, benchmarks_path=BENCHMARKS)
    assert "| orchestrator | 2,100 | 420 | 850 | 1,200 | $0.0174 | [measured] |" in markdown
    assert "| hr_specialist | 3,400 | 610 | 2,600 | 0 | $0.0201 | [measured] |" in markdown
    assert "| finance_specialist | 3,100 | 540 | 2,600 | 0 | $0.0182 | [measured] |" in markdown


def test_dashboard_every_table_row_carries_a_provenance_tag(synth_run: Path) -> None:
    markdown = build_dashboard(synth_run, benchmarks_path=BENCHMARKS)
    for line in markdown.splitlines():
        if not line.startswith("|") or line.startswith("| ---") or line.startswith("| Metric"):
            continue
        if line.startswith("| Agent"):
            continue
        assert "[measured]" in line or "[assumption]" in line, line


def test_dashboard_renders_without_benchmarks_file(synth_run: Path, tmp_path: Path) -> None:
    markdown = build_dashboard(synth_run, benchmarks_path=tmp_path / "missing.json")
    assert "[assumption]" not in markdown
    assert "baseline unavailable" in markdown.lower()
    assert "[measured]" in markdown


def test_render_prints_rich_tables_and_writes_file(
    synth_run: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    markdown = render(synth_run, benchmarks_path=BENCHMARKS)
    out = capsys.readouterr().out
    assert "run_alpha" in out
    assert "Denials encountered" in out
    assert (synth_run / "dashboard.md").read_text(encoding="utf-8") == markdown
