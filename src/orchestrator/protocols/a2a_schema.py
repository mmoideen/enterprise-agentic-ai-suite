"""A2A-inspired inter-agent message protocol.

FROZEN CONTRACT — coordinate before changing; the engine, all agent
adapters, tests, and committed sample artifacts depend on it.

Honesty note (PRD §5.3): this protocol is *modeled on* the open A2A
protocol's concepts — task lifecycle, messages with parts, artifacts — to
demonstrate structured agent-to-agent communication. It does NOT claim A2A
spec compliance: there are no agent cards and no JSON-RPC transport. The
deterministic orchestration engine routes envelopes in-process.

Money fields use ``Decimal`` (serialized as JSON strings by Pydantic) —
float arithmetic has no place in compensation or budget figures.
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

PROTOCOL_VERSION = "1.0"

# --------------------------------------------------------------------------
# Task lifecycle
# --------------------------------------------------------------------------

TaskState = Literal["submitted", "working", "input_required", "completed", "failed"]

VALID_TRANSITIONS: dict[TaskState, frozenset[TaskState]] = {
    "submitted": frozenset({"working", "failed"}),
    "working": frozenset({"working", "input_required", "completed", "failed"}),
    "input_required": frozenset({"working", "failed"}),
    "completed": frozenset(),
    "failed": frozenset(),
}


def can_transition(current: TaskState, new: TaskState) -> bool:
    """True if the task lifecycle permits moving from ``current`` to ``new``."""
    return new in VALID_TRANSITIONS[current]


# --------------------------------------------------------------------------
# Message parts
# --------------------------------------------------------------------------


class TextPart(BaseModel):
    kind: Literal["text"] = "text"
    text: str


class DataPart(BaseModel):
    """Structured payload; ``schema_name`` names the Pydantic model in this module."""

    kind: Literal["data"] = "data"
    schema_name: str
    data: dict[str, Any]


Part = Annotated[TextPart | DataPart, Field(discriminator="kind")]


class A2AMessage(BaseModel):
    message_id: str = Field(default_factory=lambda: f"msg_{uuid4().hex[:12]}")
    task_id: str
    context_id: str  # == run_id
    role: Literal["user", "agent"]
    parts: list[Part]
    ts: datetime = Field(default_factory=lambda: datetime.now(UTC))


class Artifact(BaseModel):
    artifact_id: str = Field(default_factory=lambda: f"art_{uuid4().hex[:12]}")
    name: str
    description: str | None = None
    parts: list[Part]


class Task(BaseModel):
    task_id: str
    context_id: str
    state: TaskState = "submitted"
    status_message: A2AMessage | None = None
    history: list[A2AMessage] = Field(default_factory=list)
    artifacts: list[Artifact] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class A2AEnvelope(BaseModel):
    """One routed protocol message between the engine and an agent."""

    schema_version: str = PROTOCOL_VERSION
    envelope_id: str = Field(default_factory=lambda: f"env_{uuid4().hex[:12]}")
    sender: str  # agent name or "engine"
    recipient: str
    kind: Literal["task_request", "task_status", "task_result"]
    task: Task
    ts: datetime = Field(default_factory=lambda: datetime.now(UTC))


# --------------------------------------------------------------------------
# Typed DataPart payloads for the headcount-approval workflow
# --------------------------------------------------------------------------


class HeadcountRequest(BaseModel):
    """Orchestrator's decomposition of the natural-language hiring goal."""

    job_profile: str
    management_level: str
    cost_center_id: str
    fiscal_quarter: str
    target_comp: Decimal
    justification: str


class HRFindings(BaseModel):
    """HR specialist verdict on level validity and compensation band fit."""

    level_valid: bool
    comp_within_band: bool
    grade_id: str | None = None
    band_min: Decimal | None = None
    band_mid: Decimal | None = None
    band_max: Decimal | None = None
    flags: list[str] = Field(default_factory=list)
    summary: str


class FinanceFindings(BaseModel):
    """Finance specialist verdict on budget availability and fiscal impact."""

    budget_available: bool
    remaining_budget: Decimal | None = None
    variance_pct: float | None = None
    projected_impact: Decimal | None = None
    flags: list[str] = Field(default_factory=list)
    summary: str


class ApprovalDecision(BaseModel):
    """The human-in-the-loop artifact. Its on-disk presence gates the commit."""

    approved: bool
    approver_sub: str
    approver_role: str
    rationale: str
    ts: datetime = Field(default_factory=lambda: datetime.now(UTC))


class CommitReceipt(BaseModel):
    """Server acknowledgement of the governed headcount commit."""

    ledger_id: str
    position_request_id: str
    committed_at: datetime


PAYLOAD_MODELS: dict[str, type[BaseModel]] = {
    m.__name__: m
    for m in (HeadcountRequest, HRFindings, FinanceFindings, ApprovalDecision, CommitReceipt)
}


def make_data_part(payload: BaseModel) -> DataPart:
    """Wrap a typed payload as a DataPart (schema_name = model class name)."""
    return DataPart(schema_name=type(payload).__name__, data=payload.model_dump(mode="json"))


def parse_data_part[M: BaseModel](part: DataPart, model: type[M]) -> M:
    """Validate a DataPart back into its typed payload.

    Raises ``ValueError`` when the part's declared schema does not match the
    requested model; pydantic ``ValidationError`` when the data is malformed.
    """
    if part.schema_name != model.__name__:
        raise ValueError(
            f"DataPart schema mismatch: expected {model.__name__}, got {part.schema_name}"
        )
    return model.model_validate(part.data)
