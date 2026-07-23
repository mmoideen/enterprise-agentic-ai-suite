"""Contract tests for the frozen A2A-inspired protocol schema."""

import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import BaseModel, ValidationError

from orchestrator.protocols.a2a_schema import (
    PAYLOAD_MODELS,
    A2AEnvelope,
    A2AMessage,
    ApprovalDecision,
    Artifact,
    CommitReceipt,
    DataPart,
    FinanceFindings,
    HeadcountRequest,
    HRFindings,
    Task,
    TaskState,
    TextPart,
    can_transition,
    make_data_part,
    parse_data_part,
)

STATES: list[TaskState] = ["submitted", "working", "input_required", "completed", "failed"]

# The full lifecycle hand-written as pairs, so the matrix test checks
# can_transition against an independent statement of the contract.
ALLOWED_TRANSITIONS: set[tuple[TaskState, TaskState]] = {
    ("submitted", "working"),
    ("submitted", "failed"),
    ("working", "working"),
    ("working", "input_required"),
    ("working", "completed"),
    ("working", "failed"),
    ("input_required", "working"),
    ("input_required", "failed"),
}


@pytest.mark.parametrize("new_state", STATES)
@pytest.mark.parametrize("current", STATES)
def test_transition_matrix(current: TaskState, new_state: TaskState) -> None:
    expected = (current, new_state) in ALLOWED_TRANSITIONS
    assert can_transition(current, new_state) is expected


def _sample_request() -> HeadcountRequest:
    return HeadcountRequest(
        job_profile="Staff Software Engineer",
        management_level="IC5",
        cost_center_id="CC-4100",
        fiscal_quarter="2026-Q3",
        target_comp=Decimal("190000.50"),
        justification="Platform scaling backlog",
    )


SAMPLE_PAYLOADS: list[BaseModel] = [
    _sample_request(),
    HRFindings(
        level_valid=True,
        comp_within_band=True,
        grade_id="SWE-IC5",
        band_min=Decimal("165000"),
        band_mid=Decimal("195000"),
        band_max=Decimal("225000"),
        flags=["comp near band mid"],
        summary="IC5 exists; target comp sits below band mid.",
    ),
    FinanceFindings(
        budget_available=True,
        remaining_budget=Decimal("650000"),
        variance_pct=-4.2,
        projected_impact=Decimal("190000"),
        flags=[],
        summary="CC-4100 Q3 remaining budget covers the request.",
    ),
    ApprovalDecision(
        approved=True,
        approver_sub="EMP-1001",
        approver_role="cxo",
        rationale="Fits band and budget",
        ts=datetime(2026, 7, 23, 14, 10, 0, tzinfo=UTC),
    ),
    CommitReceipt(
        ledger_id="led_0001",
        position_request_id="POS-9001",
        committed_at=datetime(2026, 7, 23, 14, 11, 0, tzinfo=UTC),
    ),
]


@pytest.mark.parametrize("payload", SAMPLE_PAYLOADS, ids=lambda p: type(p).__name__)
def test_data_part_round_trip(payload: BaseModel) -> None:
    part = make_data_part(payload)
    assert part.kind == "data"
    assert part.schema_name == type(payload).__name__
    assert part.schema_name in PAYLOAD_MODELS
    restored = parse_data_part(part, type(payload))
    assert restored == payload


def test_parse_data_part_schema_mismatch_raises_value_error() -> None:
    part = make_data_part(_sample_request())
    with pytest.raises(ValueError, match="schema mismatch"):
        parse_data_part(part, HRFindings)


def test_data_part_serializes_decimal_as_string() -> None:
    part = make_data_part(_sample_request())
    assert part.data["target_comp"] == "190000.50"
    restored = parse_data_part(part, HeadcountRequest)
    assert isinstance(restored.target_comp, Decimal)
    assert restored.target_comp == Decimal("190000.50")


def test_task_defaults_and_lifecycle_start() -> None:
    task = Task(task_id="task_1", context_id="run_1")
    assert task.state == "submitted"
    assert task.history == []
    assert task.artifacts == []
    assert task.created_at.tzinfo is not None


def test_task_rejects_unknown_state() -> None:
    with pytest.raises(ValidationError):
        Task.model_validate({"task_id": "task_1", "context_id": "run_1", "state": "paused"})


def test_message_parts_discriminated_union() -> None:
    message = A2AMessage.model_validate(
        {
            "task_id": "task_1",
            "context_id": "run_1",
            "role": "user",
            "parts": [
                {"kind": "text", "text": "hire someone"},
                {"kind": "data", "schema_name": "HeadcountRequest", "data": {}},
            ],
        }
    )
    assert isinstance(message.parts[0], TextPart)
    assert isinstance(message.parts[1], DataPart)


def test_envelope_rejects_unknown_kind() -> None:
    task = Task(task_id="task_1", context_id="run_1")
    envelope = A2AEnvelope(
        sender="engine", recipient="hr_specialist", kind="task_request", task=task
    )
    raw = envelope.model_dump()
    raw["kind"] = "broadcast"
    with pytest.raises(ValidationError):
        A2AEnvelope.model_validate(raw)


def test_full_envelope_json_round_trip_preserves_decimal() -> None:
    request = _sample_request()
    task = Task(
        task_id="task_1",
        context_id="run_1",
        state="working",
        history=[
            A2AMessage(
                task_id="task_1",
                context_id="run_1",
                role="user",
                parts=[TextPart(text="Hire a Staff Engineer in Q3 for $190k")],
            )
        ],
        artifacts=[Artifact(name="headcount_request", parts=[make_data_part(request)])],
    )
    envelope = A2AEnvelope(sender="orchestrator", recipient="engine", kind="task_result", task=task)

    raw = envelope.model_dump_json()
    wire = json.loads(raw)
    wire_part = wire["task"]["artifacts"][0]["parts"][0]
    assert wire_part["data"]["target_comp"] == "190000.50"  # Decimal rides as a JSON string

    restored = A2AEnvelope.model_validate_json(raw)
    assert restored.model_dump() == envelope.model_dump()
    restored_part = restored.task.artifacts[0].parts[0]
    assert isinstance(restored_part, DataPart)
    parsed = parse_data_part(restored_part, HeadcountRequest)
    assert isinstance(parsed.target_comp, Decimal)
    assert parsed.target_comp == Decimal("190000.50")
