"""CXO value dashboard: measured telemetry vs assumption-tagged baselines (PRD §5.5).

Every numeric row carries a provenance tag — ``[measured]`` when derived from
recorded telemetry or on-disk run artifacts, ``[assumption]`` when derived
from ``config/benchmarks.json``. The two are never blended silently: when the
benchmarks file (or the workflow's entry in it) is missing, the comparison
section says "baseline unavailable" instead of inventing numbers.

Human-wait measurement: while a run sits at the gate, ``state.updated_at`` is
the moment it entered ``awaiting_approval``; after resume that timestamp has
moved on, so the dashboard falls back to the last pre-gate ``agent_turn``
timestamp (the finance completion, milliseconds before the gate) — still a
measured quantity from telemetry.
"""

import json
from pathlib import Path

from pydantic import BaseModel
from rich.console import Console
from rich.table import Table

from orchestrator.hitl.gate import load_decision
from orchestrator.state import RunState, load_state
from telemetry.context import now_ts, parse_ts
from telemetry.parser import RunRecord, parse_run_dir
from telemetry.stats import RunStats

MEASURED = "[measured]"
ASSUMPTION = "[assumption]"
DASHBOARD_FILENAME = "dashboard.md"
DEFAULT_BENCHMARKS_PATH = Path("config/benchmarks.json")

_PRE_GATE_MAX_TASK_INDEX = 2


class MetricRow(BaseModel):
    label: str
    value: str
    provenance: str


class AgentRow(BaseModel):
    agent: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0


class DashboardData(BaseModel):
    """Everything both renderers (markdown and Rich) need, computed once."""

    run_id: str
    workflow: str
    goal: str
    generated_at: str
    cycle_rows: list[MetricRow]
    cost_rows: list[MetricRow]
    agent_rows: list[AgentRow]
    governance_rows: list[MetricRow]
    comparison_rows: list[MetricRow]
    comparison_note: str


def _load_baseline_minutes(benchmarks_path: Path, workflow: str) -> float | None:
    if not benchmarks_path.exists():
        return None
    try:
        payload = json.loads(benchmarks_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    entry = payload.get("workflows", {}).get(workflow)
    if not isinstance(entry, dict):
        return None
    minutes = entry.get("manual_baseline_minutes")
    if isinstance(minutes, bool) or not isinstance(minutes, int | float):
        return None
    return float(minutes)


def _human_wait_minutes(state: RunState, record: RunRecord, run_dir: Path) -> float | None:
    decision = load_decision(run_dir)
    if decision is None:
        return None
    if state.phase == "awaiting_approval":
        entered = parse_ts(state.updated_at)
    else:
        pre_gate = [t for t in record.agent_turns if t.task_index <= _PRE_GATE_MAX_TASK_INDEX]
        if not pre_gate:
            return None
        entered = parse_ts(max(turn.ts for turn in pre_gate))
    wait = (decision.ts - entered).total_seconds() / 60
    return wait if wait >= 0 else None


def _compute(run_dir: Path, benchmarks_path: Path) -> DashboardData:
    record = parse_run_dir(run_dir)
    stats = RunStats.from_record(record)
    state = load_state(run_dir)

    cycle_rows = [
        MetricRow(
            label="Automated compute time",
            value=f"{stats.automated_duration_minutes:.2f} min",
            provenance=MEASURED,
        )
    ]
    if record.events:
        wall = (parse_ts(record.events[-1].ts) - parse_ts(record.events[0].ts)).total_seconds() / 60
        cycle_rows.append(
            MetricRow(
                label="Wall-clock time (first to last event)",
                value=f"{wall:.2f} min",
                provenance=MEASURED,
            )
        )
    wait = _human_wait_minutes(state, record, run_dir)
    if wait is not None:
        cycle_rows.append(
            MetricRow(label="Human approval wait", value=f"{wait:.2f} min", provenance=MEASURED)
        )

    cache_fraction = stats.cache_read_tokens / stats.prompt_tokens if stats.prompt_tokens else 0.0
    cost_rows = [
        MetricRow(label="Total cost", value=f"${stats.cost_usd:.4f}", provenance=MEASURED),
        MetricRow(
            label="Total prompt tokens", value=f"{stats.prompt_tokens:,}", provenance=MEASURED
        ),
        MetricRow(
            label="Total output tokens", value=f"{stats.output_tokens:,}", provenance=MEASURED
        ),
        MetricRow(label="Cache read fraction", value=f"{cache_fraction:.1%}", provenance=MEASURED),
    ]

    per_agent: dict[str, AgentRow] = {}
    for turn in record.agent_turns:
        row = per_agent.setdefault(turn.agent_name, AgentRow(agent=turn.agent_name))
        row.input_tokens += turn.input_tokens
        row.output_tokens += turn.output_tokens
        row.cache_read_tokens += turn.cache_read_tokens
        row.cache_write_tokens += turn.cache_write_tokens
        row.cost_usd += turn.cost_usd
    agent_rows = list(per_agent.values())

    redacted = sorted({field for span in record.tool_spans for field in span.redacted_fields})
    governance_rows = [
        MetricRow(
            label="Tool calls (including denials)",
            value=str(stats.tool_calls),
            provenance=MEASURED,
        ),
        MetricRow(label="Denials encountered", value=str(stats.denials), provenance=MEASURED),
        MetricRow(
            label="Distinct redacted fields observed",
            value=", ".join(redacted) if redacted else "none observed",
            provenance=MEASURED,
        ),
    ]

    baseline = _load_baseline_minutes(benchmarks_path, state.workflow)
    comparison_rows: list[MetricRow] = []
    if baseline is None:
        comparison_note = (
            f"Manual baseline unavailable — no benchmark entry for workflow "
            f"'{state.workflow}' in {benchmarks_path}; no comparison figures rendered."
        )
    else:
        comparison_rows.append(
            MetricRow(label="Manual baseline", value=f"{baseline:.0f} min", provenance=ASSUMPTION)
        )
        if stats.automated_duration_minutes > 0:
            ratio = baseline / stats.automated_duration_minutes
            comparison_rows.append(
                MetricRow(
                    label="Speedup vs manual baseline",
                    value=f"≈{ratio:.0f}x faster than manual baseline",
                    provenance=ASSUMPTION,
                )
            )
        comparison_note = (
            "Baseline figures are illustrative assumptions from the benchmarks file; "
            "every row derived from them carries the assumption tag."
        )

    return DashboardData(
        run_id=state.run_id,
        workflow=state.workflow,
        goal=state.goal,
        generated_at=now_ts(),
        cycle_rows=cycle_rows,
        cost_rows=cost_rows,
        agent_rows=agent_rows,
        governance_rows=governance_rows,
        comparison_rows=comparison_rows,
        comparison_note=comparison_note,
    )


def _metric_table(title: str, rows: list[MetricRow]) -> list[str]:
    lines = [f"## {title}", "", "| Metric | Value | Provenance |", "| --- | --- | --- |"]
    lines.extend(f"| {row.label} | {row.value} | {row.provenance} |" for row in rows)
    lines.append("")
    return lines


def _markdown(data: DashboardData) -> str:
    lines = [
        f"# CXO Value Dashboard — {data.run_id}",
        "",
        f"- Workflow: `{data.workflow}`",
        f"- Goal: {data.goal}",
        f"- Generated: {data.generated_at}",
        "",
    ]
    lines.extend(_metric_table("Cycle time", data.cycle_rows))
    lines.extend(_metric_table("Cost & tokens", data.cost_rows))
    if data.agent_rows:
        lines.extend(
            [
                "### Tokens by agent",
                "",
                "| Agent | Input | Output | Cache read | Cache write | Cost | Provenance |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        lines.extend(
            f"| {row.agent} | {row.input_tokens:,} | {row.output_tokens:,} "
            f"| {row.cache_read_tokens:,} | {row.cache_write_tokens:,} "
            f"| ${row.cost_usd:.4f} | {MEASURED} |"
            for row in data.agent_rows
        )
        lines.append("")
    lines.extend(_metric_table("Governance evidence", data.governance_rows))
    lines.extend(["## Manual-process comparison", ""])
    if data.comparison_rows:
        lines.extend(["| Metric | Value | Provenance |", "| --- | --- | --- |"])
        lines.extend(
            f"| {row.label} | {row.value} | {row.provenance} |" for row in data.comparison_rows
        )
        lines.append("")
    lines.extend([f"_{data.comparison_note}_", ""])
    return "\n".join(lines)


def _write(run_dir: Path, markdown: str) -> None:
    (run_dir / DASHBOARD_FILENAME).write_text(markdown, encoding="utf-8")


def build_dashboard(run_dir: Path, benchmarks_path: Path = DEFAULT_BENCHMARKS_PATH) -> str:
    """Build the dashboard markdown, write ``run_dir/dashboard.md``, return it."""
    data = _compute(run_dir, benchmarks_path)
    markdown = _markdown(data)
    _write(run_dir, markdown)
    return markdown


def render(run_dir: Path, benchmarks_path: Path = DEFAULT_BENCHMARKS_PATH) -> str:
    """Build + write the markdown dashboard and print Rich tables to the console."""
    data = _compute(run_dir, benchmarks_path)
    markdown = _markdown(data)
    _write(run_dir, markdown)

    console = Console()
    table = Table(title=f"CXO value dashboard — {data.run_id}")
    table.add_column("metric", style="bold")
    table.add_column("value")
    table.add_column("provenance")
    sections = [
        ("Cycle time", data.cycle_rows),
        ("Cost & tokens", data.cost_rows),
        ("Governance evidence", data.governance_rows),
        ("Manual-process comparison", data.comparison_rows),
    ]
    for section_title, rows in sections:
        if not rows:
            continue
        table.add_section()
        table.add_row(f"[bold underline]{section_title}[/bold underline]", "", "")
        for row in rows:
            table.add_row(row.label, row.value, row.provenance)
    console.print(table)

    if data.agent_rows:
        agent_table = Table(title="Tokens by agent")
        for column in ("agent", "input", "output", "cache read", "cache write", "cost"):
            agent_table.add_column(column)
        for row in data.agent_rows:
            agent_table.add_row(
                row.agent,
                f"{row.input_tokens:,}",
                f"{row.output_tokens:,}",
                f"{row.cache_read_tokens:,}",
                f"{row.cache_write_tokens:,}",
                f"${row.cost_usd:.4f}",
            )
        console.print(agent_table)

    console.print(data.comparison_note)
    console.print(f"written to {run_dir / DASHBOARD_FILENAME}")
    return markdown
