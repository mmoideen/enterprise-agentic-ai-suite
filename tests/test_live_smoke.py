"""Live SDK smoke tests — real Claude API calls, real MCP server subprocess.

Skipped unless ``CLAUDE_LIVE_TESTS=1`` (and excluded from CI via the ``live``
marker). Test 2 is the wave's definition of done: the full live workflow
reaches the approval gate with correct typed findings, one ``agent_turn`` per
delegated task, and server ``tool_span``s in the same run directory sharing
the run's trace id.
"""

import os
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest

from core.config import get_settings

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("CLAUDE_LIVE_TESTS") != "1",
        reason="set CLAUDE_LIVE_TESTS=1 to run live SDK tests",
    ),
]

GOAL = "Hire a Staff Software Engineer in Q3 for $190,000 in Platform Engineering"


@pytest.fixture
def runs_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "runs"
    monkeypatch.setenv("TELEMETRY_DIR", str(root))
    get_settings.cache_clear()
    yield root
    get_settings.cache_clear()


async def test_bare_sdk_round_trip() -> None:
    """The SDK reaches the Claude API through local CLI credentials."""
    from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query

    result = None
    async for message in query(
        prompt="Reply with exactly: OK",
        options=ClaudeAgentOptions(setting_sources=[], tools=[], max_turns=2),
    ):
        if isinstance(message, ResultMessage):
            result = message

    assert result is not None, "no ResultMessage received from the SDK"
    assert result.usage is not None
    assert result.usage.get("input_tokens", 0) > 0


async def test_full_live_workflow_reaches_approval_gate(runs_root: Path) -> None:
    """decompose → HR → Finance live, parking at the gate with a joined trace."""
    from orchestrator.agents.factory import build_adapters
    from orchestrator.engine import WorkflowEngine
    from orchestrator.live_server import running_mcp_server
    from orchestrator.state import new_run_id, run_dir_for
    from telemetry.context import new_trace_id
    from telemetry.events import AgentTurnEvent, ToolSpanEvent, event_from_json_line

    run_id = new_run_id()
    run_dir = run_dir_for(run_id)
    run_dir.mkdir(parents=True, exist_ok=True)

    with running_mcp_server(run_dir=run_dir) as server_url:
        adapters = build_adapters("live", server_url=server_url, trace_id=new_trace_id())
        engine = WorkflowEngine(adapters, run_dir=run_dir)
        state = await engine.start(GOAL)

    assert state.phase == "awaiting_approval"
    assert state.task.state == "input_required"

    request = state.headcount_request
    assert request is not None
    assert request.job_profile == "Staff Software Engineer"
    assert request.management_level == "IC5"
    assert request.cost_center_id == "CC-4100"
    assert request.fiscal_quarter == "FY26-Q3"
    assert request.target_comp == Decimal("190000")

    assert state.hr_findings is not None
    assert state.hr_findings.level_valid
    assert state.hr_findings.comp_within_band

    assert state.finance_findings is not None
    assert state.finance_findings.budget_available

    agent_events = [
        event_from_json_line(line)
        for line in (run_dir / "telemetry-agents.jsonl").read_text().splitlines()
        if line.strip()
    ]
    turns = [event for event in agent_events if isinstance(event, AgentTurnEvent)]
    assert len(turns) == 3
    assert {turn.agent_name for turn in turns} == {
        "orchestrator",
        "hr_specialist",
        "finance_specialist",
    }
    assert all(turn.cost_usd >= 0 for turn in turns)
    assert all(turn.trace_id == state.trace_id for turn in turns)

    server_path = run_dir / "telemetry-server.jsonl"
    assert server_path.exists(), "server subprocess wrote no telemetry into the run dir"
    server_events = [
        event_from_json_line(line) for line in server_path.read_text().splitlines() if line.strip()
    ]
    spans = [event for event in server_events if isinstance(event, ToolSpanEvent)]
    shared = [span for span in spans if span.trace_id == state.trace_id]
    assert shared, "no tool_span from the server subprocess shares the run's trace_id"
    span_tools = {span.tool_name for span in shared}
    assert "get_compensation_grade" in span_tools
    assert "query_financial_variance" in span_tools
