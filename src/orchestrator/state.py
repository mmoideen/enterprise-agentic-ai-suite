"""Run-state persistence for the headcount-approval workflow (PRD §5.4).

The engine persists a full ``RunState`` snapshot after every phase change so
any process — the approval CLI, a crash-recovery resume, the value dashboard —
can reconstruct the run purely from disk. Writes are atomic (tmp file +
``os.replace``) so a concurrent reader never observes a torn file.
"""

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from core.config import get_settings
from orchestrator.protocols.a2a_schema import (
    CommitReceipt,
    FinanceFindings,
    HeadcountRequest,
    HRFindings,
    Task,
)
from telemetry.context import now_ts

STATE_FILENAME = "state.json"

Phase = Literal[
    "decomposing",
    "hr_review",
    "finance_review",
    "awaiting_approval",
    "committing",
    "done",
    "failed",
]


class RunState(BaseModel):
    """Everything needed to resume, inspect, or report on one workflow run."""

    run_id: str
    trace_id: str
    goal: str
    workflow: str = "headcount_approval"
    phase: Phase
    task: Task
    created_at: str = Field(default_factory=now_ts)
    updated_at: str = Field(default_factory=now_ts)
    headcount_request: HeadcountRequest | None = None
    hr_findings: HRFindings | None = None
    finance_findings: FinanceFindings | None = None
    receipt: CommitReceipt | None = None
    failure_reason: str | None = None


def runs_root() -> Path:
    """Directory holding all run directories (``Settings.telemetry_dir``)."""
    return get_settings().telemetry_dir


def run_dir_for(run_id: str) -> Path:
    """Directory owned by one run: state, approval, telemetry, dashboard."""
    return runs_root() / run_id


def new_run_id() -> str:
    """Timestamp-derived run id, suffixed ``-2``, ``-3``, … on collision."""
    base = f"run_{datetime.now(UTC):%Y%m%d_%H%M%S}"
    candidate = base
    suffix = 2
    while run_dir_for(candidate).exists():
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


def state_path(run_dir: Path) -> Path:
    """Location of the persisted ``RunState`` inside ``run_dir``."""
    return run_dir / STATE_FILENAME


def atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically (same-directory tmp + ``os.replace``)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def save_state(run_dir: Path, state: RunState) -> Path:
    """Persist ``state`` atomically, stamping ``updated_at`` with the write time."""
    state.updated_at = now_ts()
    path = state_path(run_dir)
    atomic_write_text(path, state.model_dump_json(indent=2))
    return path


def load_state(run_dir: Path) -> RunState:
    """Load the persisted ``RunState``; ``FileNotFoundError`` when absent."""
    path = state_path(run_dir)
    if not path.exists():
        raise FileNotFoundError(f"no {STATE_FILENAME} found in {run_dir}")
    return RunState.model_validate_json(path.read_text(encoding="utf-8"))
