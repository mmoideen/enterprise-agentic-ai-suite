"""Adapter factory: builds the four live SDK-backed agent adapters (PRD §5.2).

Each adapter carries its own role-scoped identity to the shared governed MCP
server, so the audit trail proves per-caller zero trust on one server:

- ``orchestrator`` — no MCP tools; pure decomposition (no token is minted).
- ``hr_specialist`` — ``hr_partner`` token; compensation-grade lookups only.
- ``finance_specialist`` — ``finance_analyst`` token; variance queries only.
- ``committer`` — ``cxo`` token (the only role holding ``headcount.commit``),
  guarded by the engine-installed ``can_use_tool`` commit guard.

Offline tests bypass this factory and hand the engine deterministic fakes;
the factory itself is importable and constructible without the SDK (the
adapter lazy-imports ``claude_agent_sdk`` inside ``handle()``).
"""

from core.identity import Role
from orchestrator.agents import prompts
from orchestrator.agents.base import AgentAdapter
from orchestrator.agents.sdk_adapter import SdkAgentAdapter
from orchestrator.protocols.a2a_schema import (
    CommitReceipt,
    FinanceFindings,
    HeadcountRequest,
    HRFindings,
)

ADAPTER_NAMES = ("orchestrator", "hr_specialist", "finance_specialist", "committer")

MODEL: str | None = None
"""Model for every agent; ``None`` uses the SDK/CLI default. Edit to pin one."""


def build_adapters(
    mode: str = "live", *, server_url: str, trace_id: str
) -> dict[str, AgentAdapter]:
    """Build the four named agent adapters for ``mode``.

    ``server_url`` is the governed MCP server's streamable-HTTP base URL
    (from ``running_mcp_server``); ``trace_id`` is the fallback trace the
    adapters stamp on ``X-Trace-Id`` when no ambient trace contextvar is set
    (the engine sets one per run, and the ambient value wins).
    """
    if mode != "live":
        raise RuntimeError(f"unknown adapter mode '{mode}'; only 'live' is supported")

    return {
        "orchestrator": SdkAgentAdapter(
            name="orchestrator",
            role=Role.manager,
            sub=prompts.ORCHESTRATOR_SUB,
            system_prompt=prompts.orchestrator_prompt(),
            allowed_tools=[],
            server_url=server_url,
            trace_id=trace_id,
            payload_model=HeadcountRequest,
            model=MODEL,
        ),
        "hr_specialist": SdkAgentAdapter(
            name="hr_specialist",
            role=Role.hr_partner,
            sub=prompts.HR_SUB,
            system_prompt=prompts.hr_prompt(),
            allowed_tools=["mcp__hcm__get_compensation_grade"],
            server_url=server_url,
            trace_id=trace_id,
            payload_model=HRFindings,
            model=MODEL,
        ),
        "finance_specialist": SdkAgentAdapter(
            name="finance_specialist",
            role=Role.finance_analyst,
            sub=prompts.FINANCE_SUB,
            system_prompt=prompts.finance_prompt(),
            allowed_tools=["mcp__hcm__query_financial_variance"],
            server_url=server_url,
            trace_id=trace_id,
            payload_model=FinanceFindings,
            model=MODEL,
        ),
        "committer": SdkAgentAdapter(
            name="committer",
            role=Role.cxo,
            sub=prompts.CXO_SUB,
            system_prompt=prompts.committer_prompt(),
            allowed_tools=["mcp__hcm__commit_headcount_request"],
            server_url=server_url,
            trace_id=trace_id,
            payload_model=CommitReceipt,
            model=MODEL,
            needs_guard=True,
        ),
    }
