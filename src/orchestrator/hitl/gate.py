"""Human-in-the-loop approval gate: the on-disk artifact and the commit guard (PRD §5.4).

Control 1 (the engine) checks the persisted ``ApprovalDecision`` before
resuming past the gate. Control 2 wraps the same check as a per-tool-call
guard that the live-integration wave plugs into the SDK's ``can_use_tool``
callback — even a prompt-injected agent cannot commit without the human
artifact on disk. Both operate purely on the run directory; this module is
SDK-free by design.
"""

import json
from collections.abc import Callable
from pathlib import Path

from pydantic import ValidationError

from orchestrator.protocols.a2a_schema import ApprovalDecision
from orchestrator.state import atomic_write_text

APPROVAL_FILENAME = "approval.json"


def approval_path(run_dir: Path) -> Path:
    """Location of the persisted ``ApprovalDecision`` inside ``run_dir``."""
    return run_dir / APPROVAL_FILENAME


def save_decision(run_dir: Path, decision: ApprovalDecision) -> Path:
    """Persist the human decision atomically (tmp + ``os.replace``)."""
    path = approval_path(run_dir)
    atomic_write_text(path, decision.model_dump_json(indent=2))
    return path


def load_decision(run_dir: Path) -> ApprovalDecision | None:
    """Load the recorded decision, or ``None`` when no human has decided yet."""
    path = approval_path(run_dir)
    if not path.exists():
        return None
    return ApprovalDecision.model_validate_json(path.read_text(encoding="utf-8"))


def commit_allowed(run_dir: Path) -> tuple[bool, str]:
    """Whether the governed commit may proceed, with a display-safe reason.

    Fails closed: no decision, a denial, or an unreadable record all block —
    any failure reading or parsing the approval file counts as invalid.
    """
    try:
        decision = load_decision(run_dir)
    except (OSError, ValidationError, json.JSONDecodeError):
        return (False, "approval record invalid")
    if decision is None:
        return (False, "no approval recorded")
    if not decision.approved:
        return (False, f"denied by {decision.approver_sub}: {decision.rationale}")
    return (True, f"approved by {decision.approver_sub}")


def make_commit_guard(run_dir: Path) -> Callable[[str], tuple[bool, str]]:
    """Per-tool-call guard: commit tools require the approval artifact.

    The returned function re-reads the run directory on every call, so a
    decision recorded (or removed) after guard construction is honored. The
    live wave adapts this into the SDK's ``can_use_tool`` callback.
    """

    def guard(tool_name: str) -> tuple[bool, str]:
        if "commit_" in tool_name:
            return commit_allowed(run_dir)
        return (True, "not a commit tool")

    return guard
