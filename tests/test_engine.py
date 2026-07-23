"""Engine state-machine tests with deterministic fake adapters (no API calls)."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from core.config import get_settings
from orchestrator.agents.base import AgentAdapter, TurnUsage
from orchestrator.engine import WorkflowEngine, WorkflowError
from orchestrator.hitl.gate import save_decision
from orchestrator.protocols.a2a_schema import (
    A2AEnvelope,
    ApprovalDecision,
    Artifact,
    CommitReceipt,
    FinanceFindings,
    HeadcountRequest,
    HRFindings,
    make_data_part,
)
from orchestrator.state import load_state, save_state
from telemetry.context import get_parent_span_id
from telemetry.events import AgentTurnEvent, event_from_json_line

GOAL = "Hire a Staff Engineer in Q3 for $190k"

REQUEST = HeadcountRequest(
    job_profile="Staff Software Engineer",
    management_level="IC5",
    cost_center_id="CC-4100",
    fiscal_quarter="2026-Q3",
    target_comp=Decimal("190000"),
    justification="Platform scaling backlog",
)
HR_FINDINGS = HRFindings(
    level_valid=True,
    comp_within_band=True,
    grade_id="SWE-IC5",
    band_min=Decimal("165000"),
    band_mid=Decimal("195000"),
    band_max=Decimal("225000"),
    summary="IC5 exists; $190k sits below band mid.",
)
FIN_FINDINGS = FinanceFindings(
    budget_available=True,
    remaining_budget=Decimal("650000"),
    variance_pct=-4.2,
    projected_impact=Decimal("190000"),
    summary="CC-4100 Q3 remaining budget covers the request.",
)
RECEIPT = CommitReceipt(
    ledger_id="led_0001",
    position_request_id="POS-9001",
    committed_at=datetime(2026, 7, 23, 18, 0, 0, tzinfo=UTC),
)


@pytest.fixture
def runs_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "runs"
    monkeypatch.setenv("TELEMETRY_DIR", str(root))
    get_settings.cache_clear()
    yield root
    get_settings.cache_clear()


class FakeAdapter:
    """Deterministic adapter returning a canned payload as a task_result artifact."""

    def __init__(self, name: str, payload: object) -> None:
        self.name = name
        self._payload = payload
        self.envelopes: list[A2AEnvelope] = []

    async def handle(self, envelope: A2AEnvelope) -> tuple[A2AEnvelope, TurnUsage]:
        self.envelopes.append(envelope)
        assert envelope.kind == "task_request"
        task = envelope.task.model_copy(deep=True)
        from pydantic import BaseModel

        assert isinstance(self._payload, BaseModel)
        task.artifacts.append(
            Artifact(name=f"{self.name}_result", parts=[make_data_part(self._payload)])
        )
        result = A2AEnvelope(sender=self.name, recipient="engine", kind="task_result", task=task)
        usage = TurnUsage(
            model="fake-model-1",
            input_tokens=100,
            output_tokens=20,
            cost_usd=0.001,
            num_model_turns=1,
            latency_ms=12.0,
        )
        return result, usage


class FakeCommitter(FakeAdapter):
    """Committer fake that consults the engine-provided commit guard."""

    def __init__(self) -> None:
        super().__init__("committer", RECEIPT)
        self.guard_calls: list[tuple[str, bool, str]] = []
        self._guard: Callable[[str], tuple[bool, str]] | None = None

    def set_commit_guard(self, guard: Callable[[str], tuple[bool, str]]) -> None:
        self._guard = guard

    async def handle(self, envelope: A2AEnvelope) -> tuple[A2AEnvelope, TurnUsage]:
        if self._guard is None:
            raise AssertionError("commit guard was never provided to the committer")
        allowed, reason = self._guard("commit_headcount_request")
        self.guard_calls.append(("commit_headcount_request", allowed, reason))
        if not allowed:
            raise PermissionError(reason)
        return await super().handle(envelope)


class SpanCapturingAdapter(FakeAdapter):
    """Fake that records the ambient parent span id seen inside handle()."""

    def __init__(self, name: str, payload: object) -> None:
        super().__init__(name, payload)
        self.seen_parent_span_ids: list[str | None] = []

    async def handle(self, envelope: A2AEnvelope) -> tuple[A2AEnvelope, TurnUsage]:
        self.seen_parent_span_ids.append(get_parent_span_id())
        return await super().handle(envelope)


class ExplodingAdapter:
    name: str = "hr_specialist"

    async def handle(self, envelope: A2AEnvelope) -> tuple[A2AEnvelope, TurnUsage]:
        raise RuntimeError("boom secret detail")


class WrongKindAdapter(FakeAdapter):
    async def handle(self, envelope: A2AEnvelope) -> tuple[A2AEnvelope, TurnUsage]:
        result, usage = await super().handle(envelope)
        wrong = result.model_copy(update={"kind": "task_status"})
        return wrong, usage


def make_fake_adapters() -> tuple[dict[str, AgentAdapter], FakeCommitter]:
    committer = FakeCommitter()
    adapters: dict[str, AgentAdapter] = {
        "orchestrator": FakeAdapter("orchestrator", REQUEST),
        "hr_specialist": FakeAdapter("hr_specialist", HR_FINDINGS),
        "finance_specialist": FakeAdapter("finance_specialist", FIN_FINDINGS),
        "committer": committer,
    }
    return adapters, committer


def read_turns(run_dir: Path) -> list[AgentTurnEvent]:
    path = run_dir / "telemetry-agents.jsonl"
    if not path.exists():
        return []
    events = [
        event_from_json_line(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return [event for event in events if isinstance(event, AgentTurnEvent)]


def approve(run_dir: Path, rationale: str = "fits band and budget") -> None:
    save_decision(
        run_dir,
        ApprovalDecision(
            approved=True, approver_sub="EMP-1001", approver_role="cxo", rationale=rationale
        ),
    )


async def test_start_reaches_approval_gate_and_persists(runs_root: Path) -> None:
    adapters, _ = make_fake_adapters()
    engine = WorkflowEngine(adapters)
    state = await engine.start(GOAL)

    assert state.phase == "awaiting_approval"
    assert state.task.state == "input_required"
    assert state.headcount_request == REQUEST
    assert state.hr_findings == HR_FINDINGS
    assert state.finance_findings == FIN_FINDINGS
    assert len(state.task.artifacts) == 3

    run_dir = runs_root / state.run_id
    on_disk = load_state(run_dir)
    assert on_disk.model_dump() == state.model_dump()
    assert not (run_dir / "state.json.tmp").exists()

    turns = read_turns(run_dir)
    assert [turn.task_index for turn in turns] == [0, 1, 2]
    assert [turn.agent_name for turn in turns] == [
        "orchestrator",
        "hr_specialist",
        "finance_specialist",
    ]
    assert len({turn.trace_id for turn in turns}) == 1
    assert turns[0].trace_id == state.trace_id


async def test_delegation_publishes_turn_span_as_ambient_parent(runs_root: Path) -> None:
    """Each delegation's ambient parent span id equals the agent_turn span emitted for it."""
    orchestrator = SpanCapturingAdapter("orchestrator", REQUEST)
    hr = SpanCapturingAdapter("hr_specialist", HR_FINDINGS)
    finance = SpanCapturingAdapter("finance_specialist", FIN_FINDINGS)
    adapters: dict[str, AgentAdapter] = {
        "orchestrator": orchestrator,
        "hr_specialist": hr,
        "finance_specialist": finance,
        "committer": FakeCommitter(),
    }
    state = await WorkflowEngine(adapters).start(GOAL)

    turns = read_turns(runs_root / state.run_id)
    span_ids = [turn.span_id for turn in turns]
    assert len(span_ids) == 3
    assert len(set(span_ids)) == len(span_ids), "agent_turn span ids must be unique"
    for adapter, turn in zip((orchestrator, hr, finance), turns, strict=True):
        assert adapter.seen_parent_span_ids == [turn.span_id]
    # The turn events themselves stay roots of the span tree.
    assert all(turn.parent_span_id is None for turn in turns)


async def test_approval_panel_names_the_next_commands(
    runs_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    adapters, _ = make_fake_adapters()
    state = await WorkflowEngine(adapters).start(GOAL)
    out = capsys.readouterr().out
    assert f"suite approve {state.run_id}" in out
    assert f"suite deny {state.run_id}" in out


async def test_approve_then_resume_completes_with_commit_turn(runs_root: Path) -> None:
    adapters, committer = make_fake_adapters()
    engine = WorkflowEngine(adapters)
    state = await engine.start(GOAL)
    run_dir = runs_root / state.run_id
    approve(run_dir)

    resumed = await engine.resume(state.run_id)
    assert resumed.phase == "done"
    assert resumed.task.state == "completed"
    assert resumed.receipt == RECEIPT

    on_disk = load_state(run_dir)
    assert on_disk.receipt == RECEIPT
    assert on_disk.phase == "done"

    turns = read_turns(run_dir)
    assert len(turns) == 4
    assert turns[3].agent_name == "committer"
    assert turns[3].task_index == 3
    assert len({turn.trace_id for turn in turns}) == 1
    assert committer.guard_calls == [("commit_headcount_request", True, "approved by EMP-1001")]
    assert (run_dir / "dashboard.md").exists()


async def test_deny_then_resume_fails_with_rationale_and_no_commit(runs_root: Path) -> None:
    adapters, committer = make_fake_adapters()
    engine = WorkflowEngine(adapters)
    state = await engine.start(GOAL)
    run_dir = runs_root / state.run_id
    save_decision(
        run_dir,
        ApprovalDecision(
            approved=False, approver_sub="EMP-1001", approver_role="cxo", rationale="budget freeze"
        ),
    )

    resumed = await engine.resume(state.run_id)
    assert resumed.phase == "failed"
    assert resumed.task.state == "failed"
    assert resumed.failure_reason == "denied: budget freeze"
    assert load_state(run_dir).failure_reason == "denied: budget freeze"

    assert len(read_turns(run_dir)) == 3  # no commit agent_turn
    assert committer.envelopes == []
    assert committer.guard_calls == []


async def test_resume_without_decision_raises(runs_root: Path) -> None:
    adapters, _ = make_fake_adapters()
    engine = WorkflowEngine(adapters)
    state = await engine.start(GOAL)

    with pytest.raises(WorkflowError, match="no approval decision"):
        await engine.resume(state.run_id)
    assert load_state(runs_root / state.run_id).phase == "awaiting_approval"


async def test_resume_on_done_run_is_idempotent(
    runs_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    adapters, _ = make_fake_adapters()
    engine = WorkflowEngine(adapters)
    state = await engine.start(GOAL)
    run_dir = runs_root / state.run_id
    approve(run_dir)
    await engine.resume(state.run_id)
    before = load_state(run_dir).model_dump()
    capsys.readouterr()

    again = await engine.resume(state.run_id)
    assert again.phase == "done"
    assert load_state(run_dir).model_dump() == before
    assert len(read_turns(run_dir)) == 4
    assert "already" in capsys.readouterr().out


async def test_resume_requires_awaiting_approval_phase(runs_root: Path) -> None:
    adapters, _ = make_fake_adapters()
    engine = WorkflowEngine(adapters)
    state = await engine.start(GOAL)
    run_dir = runs_root / state.run_id

    tampered = load_state(run_dir)
    tampered.phase = "hr_review"
    save_state(run_dir, tampered)

    with pytest.raises(WorkflowError, match="hr_review"):
        await engine.resume(state.run_id)


async def test_adapter_exception_marks_run_failed_with_safe_reason(runs_root: Path) -> None:
    adapters, _ = make_fake_adapters()
    adapters["hr_specialist"] = ExplodingAdapter()
    engine = WorkflowEngine(adapters)

    with pytest.raises(WorkflowError) as excinfo:
        await engine.start(GOAL)
    assert "boom secret detail" not in str(excinfo.value)

    (run_dir,) = list(runs_root.iterdir())
    state = load_state(run_dir)
    assert state.phase == "failed"
    assert state.task.state == "failed"
    assert state.failure_reason is not None
    assert "hr_specialist" in state.failure_reason
    assert "boom secret detail" not in state.failure_reason


async def test_wrong_envelope_kind_marks_run_failed(runs_root: Path) -> None:
    adapters, _ = make_fake_adapters()
    adapters["finance_specialist"] = WrongKindAdapter("finance_specialist", FIN_FINDINGS)
    engine = WorkflowEngine(adapters)

    with pytest.raises(WorkflowError, match="task_status"):
        await engine.start(GOAL)
    (run_dir,) = list(runs_root.iterdir())
    assert load_state(run_dir).phase == "failed"


async def test_missing_adapter_is_workflow_error(runs_root: Path) -> None:
    engine = WorkflowEngine({})
    with pytest.raises(WorkflowError, match="orchestrator"):
        await engine.start(GOAL)


async def test_crash_resume_works_purely_from_disk(runs_root: Path) -> None:
    adapters_one, _ = make_fake_adapters()
    state = await WorkflowEngine(adapters_one).start(GOAL)
    run_dir = runs_root / state.run_id
    approve(run_dir)

    adapters_two, committer_two = make_fake_adapters()
    resumed = await WorkflowEngine(adapters_two).resume(state.run_id)

    assert resumed.phase == "done"
    assert resumed.receipt == RECEIPT
    assert resumed.trace_id == state.trace_id
    assert committer_two.guard_calls, "fresh committer never consulted the guard"
    turns = read_turns(run_dir)
    assert len(turns) == 4
    assert {turn.trace_id for turn in turns} == {state.trace_id}
