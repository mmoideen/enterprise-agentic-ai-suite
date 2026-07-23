"""Deterministic workflow engine for the headcount-approval scenario (PRD §5).

The engine owns control flow — task state machine, A2A envelope routing,
state persistence, telemetry emission. Agents (behind ``AgentAdapter``) own
reasoning. The engine never calls an LLM or SDK; it routes envelopes,
enforces the task lifecycle with ``can_transition``, persists ``RunState``
after every phase change, and emits exactly one ``agent_turn`` event per
delegated task.

Specialist findings that fail validation (level invalid, comp out of band,
budget unavailable) are surfaced as flags at the approval gate — they never
auto-fail the run. Deciding on flagged requests is precisely the human's job.
"""

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel
from rich.console import Console
from rich.panel import Panel

from orchestrator.agents.base import AgentAdapter, TurnUsage
from orchestrator.hitl.gate import load_decision, make_commit_guard
from orchestrator.protocols.a2a_schema import (
    A2AEnvelope,
    A2AMessage,
    Artifact,
    CommitReceipt,
    DataPart,
    FinanceFindings,
    HeadcountRequest,
    HRFindings,
    Part,
    Task,
    TaskState,
    TextPart,
    can_transition,
    make_data_part,
    parse_data_part,
)
from orchestrator.state import (
    RunState,
    load_state,
    new_run_id,
    run_dir_for,
    save_state,
)
from telemetry.context import (
    get_trace_id_or_new,
    new_span_id,
    new_trace_id,
    now_ts,
    set_parent_span_id,
    set_trace_id,
)
from telemetry.events import AgentTurnEvent
from telemetry.writer import TelemetryWriter, writer_for_run


class WorkflowError(RuntimeError):
    """The workflow cannot proceed; the message is safe to display."""


def gate_flags(state: RunState) -> list[str]:
    """Flags the human should see at the gate: specialist flags + derived ones."""
    flags: list[str] = []
    hr = state.hr_findings
    fin = state.finance_findings
    if hr is not None:
        flags.extend(hr.flags)
        if not hr.level_valid:
            flags.append("hr: management level not valid for this job profile")
        if not hr.comp_within_band:
            flags.append("hr: target comp outside the compensation band")
    if fin is not None:
        flags.extend(fin.flags)
        if not fin.budget_available:
            flags.append("finance: insufficient remaining budget")
    deduped: list[str] = []
    for flag in flags:
        if flag not in deduped:
            deduped.append(flag)
    return deduped


class WorkflowEngine:
    """Routes envelopes through the specialist pipeline and the HITL gate."""

    def __init__(self, adapters: dict[str, AgentAdapter], run_dir: Path | None = None) -> None:
        self._adapters = adapters
        self._run_dir = run_dir
        self._console = Console()

    async def start(self, goal: str) -> RunState:
        """Run decompose → HR → Finance, then park at the approval gate."""
        run_id = self._run_dir.name if self._run_dir is not None else new_run_id()
        run_dir = self._run_dir if self._run_dir is not None else run_dir_for(run_id)
        run_dir.mkdir(parents=True, exist_ok=True)

        set_trace_id(new_trace_id())
        trace_id = get_trace_id_or_new()
        writer = writer_for_run(run_dir, "agents")
        task = Task(task_id=f"task_{uuid4().hex[:12]}", context_id=run_id)
        state = RunState(
            run_id=run_id, trace_id=trace_id, goal=goal, phase="decomposing", task=task
        )
        save_state(run_dir, state)

        request = await self._delegate(
            state, run_dir, writer, "orchestrator", 0, [TextPart(text=goal)], HeadcountRequest
        )
        state.headcount_request = request
        state.phase = "hr_review"
        save_state(run_dir, state)

        hr = await self._delegate(
            state, run_dir, writer, "hr_specialist", 1, [make_data_part(request)], HRFindings
        )
        state.hr_findings = hr
        state.phase = "finance_review"
        save_state(run_dir, state)

        fin = await self._delegate(
            state,
            run_dir,
            writer,
            "finance_specialist",
            2,
            [make_data_part(request), make_data_part(hr)],
            FinanceFindings,
        )
        state.finance_findings = fin
        self._advance(state, run_dir, "input_required")
        state.phase = "awaiting_approval"
        save_state(run_dir, state)

        self._print_approval_panel(state)
        return state

    async def resume(self, run_id: str) -> RunState:
        """Apply the recorded human decision: deny → failed, approve → commit."""
        run_dir = self._run_dir if self._run_dir is not None else run_dir_for(run_id)
        try:
            state = load_state(run_dir)
        except FileNotFoundError as exc:
            raise WorkflowError(f"no run state found for '{run_id}' in {run_dir}") from exc

        if state.phase in ("done", "failed"):
            self._console.print(
                f"run {state.run_id} is already '{state.phase}'; nothing to resume."
            )
            return state
        if state.phase != "awaiting_approval":
            raise WorkflowError(
                f"run {state.run_id} is in phase '{state.phase}'; "
                "only runs awaiting approval can be resumed"
            )

        decision = load_decision(run_dir)
        if decision is None:
            raise WorkflowError(
                f"no approval decision recorded for run {state.run_id}; "
                f"run `suite approve {state.run_id}` or "
                f'`suite deny {state.run_id} --reason "..."` first'
            )

        set_trace_id(state.trace_id)

        if not decision.approved:
            self._advance(state, run_dir, "failed")
            state.phase = "failed"
            state.failure_reason = f"denied: {decision.rationale}"
            save_state(run_dir, state)
            self._console.print(
                f"run {state.run_id} denied by {decision.approver_sub}: {decision.rationale}"
            )
            return state

        state.phase = "committing"
        self._advance(state, run_dir, "working")
        save_state(run_dir, state)

        if state.headcount_request is None:
            reason = "state carries no HeadcountRequest to commit"
            self._fail(state, run_dir, reason)
            raise WorkflowError(reason)

        committer = self._adapters.get("committer")
        if committer is not None:
            guard = make_commit_guard(run_dir)
            set_guard = getattr(committer, "set_commit_guard", None)
            if callable(set_guard):
                set_guard(guard)

        writer = writer_for_run(run_dir, "agents")
        task_index = len(state.task.artifacts)
        receipt = await self._delegate(
            state,
            run_dir,
            writer,
            "committer",
            task_index,
            [make_data_part(state.headcount_request), make_data_part(decision)],
            CommitReceipt,
        )
        self._advance(state, run_dir, "completed")
        state.receipt = receipt
        state.phase = "done"
        save_state(run_dir, state)

        self._render_dashboard_best_effort(run_dir)
        self._console.print(
            f"run {state.run_id} completed — ledger {receipt.ledger_id}, "
            f"position request {receipt.position_request_id}"
        )
        return state

    async def _delegate[M: BaseModel](
        self,
        state: RunState,
        run_dir: Path,
        writer: TelemetryWriter,
        agent_name: str,
        task_index: int,
        parts: list[Part],
        expected: type[M],
    ) -> M:
        """Route one task_request to ``agent_name`` and return its typed payload."""
        message = A2AMessage(
            task_id=state.task.task_id, context_id=state.run_id, role="user", parts=parts
        )
        state.task.history.append(message)
        envelope = A2AEnvelope(
            sender="engine",
            recipient=agent_name,
            kind="task_request",
            task=state.task.model_copy(deep=True),
        )
        # The agent-turn span id is generated before delegating and published
        # as the ambient parent span, so tool_spans emitted server-side during
        # this delegation parent to the agent_turn event emitted below.
        span_id = new_span_id()
        set_parent_span_id(span_id)
        try:
            adapter = self._require_adapter(agent_name)
            result, usage = await adapter.handle(envelope)
            if result.kind != "task_result":
                raise WorkflowError(
                    f"{agent_name} returned envelope kind '{result.kind}'; expected 'task_result'"
                )
            payload, artifact = self._extract_result(result, expected, agent_name)
        except WorkflowError as exc:
            self._fail(state, run_dir, str(exc))
            raise
        except Exception as exc:
            reason = f"{agent_name} adapter raised {type(exc).__name__}"
            self._fail(state, run_dir, reason)
            raise WorkflowError(reason) from exc

        self._advance(state, run_dir, "working")
        state.task.artifacts.append(artifact)
        self._emit_turn(writer, state, agent_name, task_index, usage, span_id)
        return payload

    def _require_adapter(self, name: str) -> AgentAdapter:
        adapter = self._adapters.get(name)
        if adapter is None:
            raise WorkflowError(f"no adapter registered for '{name}'")
        return adapter

    def _extract_result[M: BaseModel](
        self, envelope: A2AEnvelope, expected: type[M], agent_name: str
    ) -> tuple[M, Artifact]:
        for artifact in reversed(envelope.task.artifacts):
            for part in artifact.parts:
                if isinstance(part, DataPart) and part.schema_name == expected.__name__:
                    try:
                        return parse_data_part(part, expected), artifact
                    except ValueError as exc:
                        raise WorkflowError(
                            f"{agent_name} returned a malformed {expected.__name__} payload"
                        ) from exc
        raise WorkflowError(
            f"{agent_name} task_result carries no {expected.__name__} DataPart artifact"
        )

    def _advance(self, state: RunState, run_dir: Path, new_state: TaskState) -> None:
        current = state.task.state
        if not can_transition(current, new_state):
            reason = f"illegal task transition {current} → {new_state}"
            self._fail(state, run_dir, reason)
            raise WorkflowError(reason)
        state.task.state = new_state
        state.task.updated_at = datetime.now(UTC)

    def _fail(self, state: RunState, run_dir: Path, reason: str) -> None:
        if can_transition(state.task.state, "failed"):
            state.task.state = "failed"
            state.task.updated_at = datetime.now(UTC)
        state.phase = "failed"
        state.failure_reason = reason
        save_state(run_dir, state)

    def _emit_turn(
        self,
        writer: TelemetryWriter,
        state: RunState,
        agent_name: str,
        task_index: int,
        usage: TurnUsage,
        span_id: str,
    ) -> None:
        writer.emit(
            AgentTurnEvent(
                trace_id=state.trace_id,
                span_id=span_id,
                ts=now_ts(),
                run_id=state.run_id,
                workflow=state.workflow,
                agent_name=agent_name,
                model=usage.model,
                task_index=task_index,
                num_model_turns=usage.num_model_turns,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_read_tokens=usage.cache_read_tokens,
                cache_write_tokens=usage.cache_write_tokens,
                cost_usd=usage.cost_usd,
                latency_ms=usage.latency_ms,
                num_tool_calls=usage.num_tool_calls,
                stop_reason=usage.stop_reason,
            )
        )

    def _print_approval_panel(self, state: RunState) -> None:
        lines: list[str] = [f"[bold]Goal[/bold]  {state.goal}", ""]
        request = state.headcount_request
        if request is not None:
            lines.extend(
                [
                    "[bold]Request[/bold]",
                    f"  profile        {request.job_profile} ({request.management_level})",
                    f"  cost center    {request.cost_center_id}   quarter {request.fiscal_quarter}",
                    f"  target comp    ${request.target_comp:,}",
                    f"  justification  {request.justification}",
                    "",
                ]
            )
        hr = state.hr_findings
        if hr is not None:
            band = "band unknown"
            if hr.band_min is not None and hr.band_mid is not None and hr.band_max is not None:
                band = f"band ${hr.band_min:,} / ${hr.band_mid:,} / ${hr.band_max:,}"
            lines.extend(
                [
                    f"[bold]HR[/bold]       level_valid={hr.level_valid}  "
                    f"comp_within_band={hr.comp_within_band}  {band}",
                    f"          {hr.summary}",
                ]
            )
        fin = state.finance_findings
        if fin is not None:
            remaining = (
                f"${fin.remaining_budget:,}" if fin.remaining_budget is not None else "unknown"
            )
            lines.extend(
                [
                    f"[bold]Finance[/bold]  budget_available={fin.budget_available}  "
                    f"remaining {remaining}",
                    f"          {fin.summary}",
                ]
            )
        flags = gate_flags(state)
        lines.extend(
            [
                "",
                f"[bold]Flags[/bold]    {'; '.join(flags) if flags else 'none'}",
                "",
                "[bold]Next[/bold]",
                f"  suite approve {state.run_id}",
                f'  suite deny {state.run_id} --reason "..."',
            ]
        )
        self._console.print(
            Panel(
                "\n".join(lines),
                title=f"Approval required — {state.run_id}",
                border_style="yellow",
            )
        )

    def _render_dashboard_best_effort(self, run_dir: Path) -> None:
        try:
            from reports.value_dashboard import build_dashboard

            build_dashboard(run_dir)
        except Exception as exc:
            self._console.print(
                f"[yellow]warning: dashboard generation failed ({type(exc).__name__})[/yellow]"
            )
