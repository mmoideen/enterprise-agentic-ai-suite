"""Agent adapter seam: the only surface the engine knows about agents.

The engine is adapter-agnostic by construction — it routes ``A2AEnvelope``s
and reads back typed payloads plus a ``TurnUsage`` record. Live SDK-backed
adapters arrive with the live-integration wave; nothing in this workstream
imports an LLM SDK or MCP client.
"""

from typing import Protocol

from pydantic import BaseModel

from orchestrator.protocols.a2a_schema import A2AEnvelope


class TurnUsage(BaseModel):
    """Token/cost/latency accounting for one delegated agent task."""

    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float
    num_model_turns: int
    latency_ms: float
    num_tool_calls: int = 0
    stop_reason: str | None = None


class AgentAdapter(Protocol):
    """One delegatable agent: takes a ``task_request``, returns a ``task_result``.

    ``handle`` receives a ``task_request`` envelope and must return a
    ``task_result`` envelope whose task carries the expected ``DataPart``
    artifact, together with the turn's usage accounting.
    """

    name: str

    async def handle(self, envelope: A2AEnvelope) -> tuple[A2AEnvelope, TurnUsage]: ...
