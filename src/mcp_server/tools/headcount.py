"""The HITL-gated write: idempotent headcount commit to a run-local ledger (PRD §4.2).

The ledger is append-only JSONL and never mutates fixtures. Idempotency key
is ``position_request_id``: a repeated commit returns the original receipt
without appending a second line.
"""

import json
import uuid
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from core.config import get_settings
from core.data import default_store
from core.identity import Principal
from mcp_server.middleware.pipeline import (
    DomainNotFound,
    DomainValidationError,
    HandlerResult,
    PolicyViolation,
    governed,
)
from mcp_server.schemas import HeadcountCommitRequest, HeadcountCommitResult
from telemetry.context import now_ts

_ledger_override: Path | None = None


def set_ledger_path(path: Path | None) -> None:
    """Override (or with ``None`` reset) the ledger location; used by tests."""
    global _ledger_override
    _ledger_override = path


def get_ledger_path() -> Path:
    """Active ledger file (``<telemetry_dir>/ledger.jsonl`` unless overridden)."""
    if _ledger_override is not None:
        return _ledger_override
    return get_settings().telemetry_dir / "ledger.jsonl"


def _find_existing(path: Path, position_request_id: str) -> HeadcountCommitResult | None:
    if not path.exists():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        if record.get("position_request_id") == position_request_id:
            return HeadcountCommitResult(
                ledger_id=record["ledger_id"],
                position_request_id=record["position_request_id"],
                committed_at=record["committed_at"],
            )
    return None


@governed("commit_headcount_request", frozenset({"headcount.commit"}))
async def commit_headcount_request(
    principal: Principal, *, request: dict[str, Any]
) -> HandlerResult:
    """Validate, band-check, and idempotently append the commit to the ledger."""
    try:
        parsed = HeadcountCommitRequest.model_validate(request)
    except ValidationError as exc:
        raise DomainValidationError("headcount request is malformed") from exc

    store = default_store()
    if store.cost_center(parsed.cost_center_id) is None:
        raise DomainNotFound("unknown cost center")
    grade = store.find_grade_for_profile(parsed.job_profile, parsed.management_level)
    if grade is None:
        raise DomainNotFound("no compensation grade for the requested job profile and level")
    if not grade.contains(parsed.target_comp):
        raise PolicyViolation(
            "target compensation is outside the grade band",
            "headcount.comp_out_of_band",
        )

    ledger = get_ledger_path()
    existing = _find_existing(ledger, parsed.position_request_id)
    if existing is not None:
        return existing.model_dump(mode="json"), None

    result = HeadcountCommitResult(
        ledger_id=f"led_{uuid.uuid4().hex[:12]}",
        position_request_id=parsed.position_request_id,
        committed_at=now_ts(),
    )
    entry = {
        "ledger_id": result.ledger_id,
        "position_request_id": result.position_request_id,
        "committed_at": result.committed_at,
        "request": parsed.model_dump(mode="json"),
    }
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")
    return result.model_dump(mode="json"), None
