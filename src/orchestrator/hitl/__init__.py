"""Human-in-the-loop gate: approval artifact persistence and commit guard."""

from orchestrator.hitl.gate import (
    APPROVAL_FILENAME,
    approval_path,
    commit_allowed,
    load_decision,
    make_commit_guard,
    save_decision,
)

__all__ = [
    "APPROVAL_FILENAME",
    "approval_path",
    "commit_allowed",
    "load_decision",
    "make_commit_guard",
    "save_decision",
]
