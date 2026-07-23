"""Thin execution runners behind the ``suite`` workflow commands.

Each function owns one command: build what it needs, drive the async engine
via ``asyncio.run``, and return the resulting ``RunState`` so callers (and
tests) can assert on it. The denial path routes no envelopes, so ``deny``
works fully offline; ``demo`` and ``approve`` run live — they boot the
governed MCP server as a subprocess for the duration of the engine phase,
with ``TELEMETRY_DIR`` pointed at the run directory so server tool spans
land next to the agent turns of the same trace.
"""

import asyncio

from rich.console import Console
from rich.table import Table

from orchestrator.agents.factory import build_adapters
from orchestrator.engine import WorkflowEngine, WorkflowError, gate_flags
from orchestrator.hitl.gate import load_decision
from orchestrator.hitl.gate import save_decision as _save_decision
from orchestrator.live_server import running_mcp_server
from orchestrator.protocols.a2a_schema import ApprovalDecision
from orchestrator.state import (
    RunState,
    load_state,
    new_run_id,
    run_dir_for,
    runs_root,
    state_path,
)
from reports import value_dashboard
from telemetry.context import new_trace_id

APPROVER_SUB = "EMP-1001"
APPROVER_ROLE = "cxo"


def run_demo(goal: str, mode: str = "live") -> RunState:
    """Start a workflow run for ``goal`` and park it at the approval gate.

    The run id/dir are created up front so the MCP server subprocess can
    write its telemetry into the run directory from the first tool call.
    ``build_adapters`` gets a fallback trace id only — the engine sets the
    authoritative trace contextvar at ``start()``, and the adapters prefer
    the ambient value when stamping ``X-Trace-Id``.
    """
    run_id = new_run_id()
    run_dir = run_dir_for(run_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    with running_mcp_server(run_dir=run_dir) as server_url:
        adapters = build_adapters(mode, server_url=server_url, trace_id=new_trace_id())
        engine = WorkflowEngine(adapters, run_dir=run_dir)
        return asyncio.run(engine.start(goal))


def _load_run(run_id: str) -> RunState:
    try:
        return load_state(run_dir_for(run_id))
    except FileNotFoundError as exc:
        raise WorkflowError(f"no run found with id '{run_id}' under {runs_root()}") from exc


def _record_decision(run_id: str, state: RunState, decision: ApprovalDecision) -> None:
    if state.phase == "awaiting_approval":
        _save_decision(run_dir_for(run_id), decision)
    elif state.phase not in ("done", "failed"):
        raise WorkflowError(
            f"run {run_id} is in phase '{state.phase}'; "
            "decisions apply only at the awaiting_approval gate"
        )


def approve_run(run_id: str, rationale: str = "Approved via CLI") -> RunState:
    """Record a human approval and resume the run through the governed commit."""
    state = _load_run(run_id)
    _record_decision(
        run_id,
        state,
        ApprovalDecision(
            approved=True,
            approver_sub=APPROVER_SUB,
            approver_role=APPROVER_ROLE,
            rationale=rationale,
        ),
    )
    if state.phase != "awaiting_approval":
        # Already done/failed: resume() short-circuits without routing envelopes.
        return asyncio.run(WorkflowEngine({}).resume(run_id))
    run_dir = run_dir_for(run_id)
    with running_mcp_server(run_dir=run_dir) as server_url:
        adapters = build_adapters(server_url=server_url, trace_id=state.trace_id)
        engine = WorkflowEngine(adapters)
        return asyncio.run(engine.resume(run_id))


def deny_run(run_id: str, reason: str) -> RunState:
    """Record a human denial; the run ends ``failed`` with the rationale."""
    state = _load_run(run_id)
    _record_decision(
        run_id,
        state,
        ApprovalDecision(
            approved=False,
            approver_sub=APPROVER_SUB,
            approver_role=APPROVER_ROLE,
            rationale=reason,
        ),
    )
    engine = WorkflowEngine({})
    return asyncio.run(engine.resume(run_id))


def status_run(run_id: str) -> RunState:
    """Print a Rich summary of the run and return its state."""
    state = _load_run(run_id)
    decision = load_decision(run_dir_for(run_id))

    table = Table(title=f"Run {state.run_id}")
    table.add_column("field", style="bold")
    table.add_column("value")
    table.add_row("phase", state.phase)
    table.add_row("task state", state.task.state)
    table.add_row("goal", state.goal)
    hr = state.hr_findings
    table.add_row(
        "hr verdict",
        f"level_valid={hr.level_valid} comp_within_band={hr.comp_within_band}" if hr else "—",
    )
    fin = state.finance_findings
    table.add_row(
        "finance verdict",
        (
            f"budget_available={fin.budget_available} "
            f"remaining={fin.remaining_budget if fin.remaining_budget is not None else '?'}"
        )
        if fin
        else "—",
    )
    flags = gate_flags(state)
    table.add_row("flags", "; ".join(flags) if flags else "none")
    if decision is None:
        table.add_row("approval", "none recorded")
    else:
        verb = "approved" if decision.approved else "denied"
        table.add_row("approval", f"{verb} by {decision.approver_sub}: {decision.rationale}")
    table.add_row("receipt", state.receipt.ledger_id if state.receipt else "—")
    if state.failure_reason:
        table.add_row("failure reason", state.failure_reason)
    Console().print(table)
    return state


def dashboard_run(run_id: str) -> str:
    """Render the CXO value dashboard (Rich console + ``dashboard.md``)."""
    run_dir = run_dir_for(run_id)
    if not state_path(run_dir).exists():
        raise WorkflowError(f"no run found with id '{run_id}' under {runs_root()}")
    return value_dashboard.render(run_dir)
