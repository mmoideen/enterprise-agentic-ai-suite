"""Offline wiring tests for the live-integration seam (CI-safe, no SDK network, no API).

Covers everything around the live SDK call itself: prompt grounding, factory
wiring, the committer's fail-closed permission decision (including the
idempotency-key rewrite on allow), robust JSON extraction, and the MCP server
subprocess lifecycle.
"""

import json
from pathlib import Path

import httpx
import pytest

from core.data import default_store
from core.identity import Role
from orchestrator.agents import prompts
from orchestrator.agents.factory import ADAPTER_NAMES, build_adapters
from orchestrator.agents.sdk_adapter import SdkAgentAdapter, extract_json_object
from orchestrator.live_server import running_mcp_server
from orchestrator.protocols.a2a_schema import (
    CommitReceipt,
    FinanceFindings,
    HeadcountRequest,
    HRFindings,
)

SERVER_URL = "http://127.0.0.1:9/mcp"
TRACE_ID = "0" * 32


def make_live_adapters() -> dict[str, object]:
    return dict(build_adapters("live", server_url=SERVER_URL, trace_id=TRACE_ID))


# -- prompts ----------------------------------------------------------------


def test_orchestrator_prompt_is_grounded_in_store_data() -> None:
    text = prompts.orchestrator_prompt()
    for cost_center in default_store().cost_centers():
        assert cost_center.cost_center_id in text
        assert cost_center.name in text
    assert "Staff Software Engineer" in text
    assert "IC5" in text
    assert "FY26-Q3" in text
    assert "CC-4100" in text


def test_specialist_prompts_name_their_single_tool() -> None:
    assert "mcp__hcm__get_compensation_grade" in prompts.hr_prompt()
    assert "mcp__hcm__query_financial_variance" in prompts.finance_prompt()
    assert "mcp__hcm__commit_headcount_request" in prompts.committer_prompt()
    # Finance must not be prompted toward any other tool.
    assert "get_employee_compensation" not in prompts.finance_prompt()


def test_payload_schemas_render_as_valid_compact_json() -> None:
    for model in (HeadcountRequest, HRFindings, FinanceFindings, CommitReceipt):
        rendered = prompts.payload_schema_json(model)
        assert "\n" not in rendered
        schema = json.loads(rendered)
        assert schema["properties"]


# -- factory ----------------------------------------------------------------


def test_factory_returns_four_wired_adapters() -> None:
    adapters = make_live_adapters()
    assert set(adapters) == set(ADAPTER_NAMES)

    orchestrator = adapters["orchestrator"]
    assert isinstance(orchestrator, SdkAgentAdapter)
    assert orchestrator.allowed_tools == []
    assert orchestrator.payload_model is HeadcountRequest
    assert not orchestrator.needs_guard

    hr = adapters["hr_specialist"]
    assert isinstance(hr, SdkAgentAdapter)
    assert hr.role is Role.hr_partner
    assert hr.sub == "EMP-1002"
    assert hr.allowed_tools == ["mcp__hcm__get_compensation_grade"]
    assert hr.payload_model is HRFindings
    assert not hr.needs_guard

    finance = adapters["finance_specialist"]
    assert isinstance(finance, SdkAgentAdapter)
    assert finance.role is Role.finance_analyst
    assert finance.sub == "EMP-1003"
    assert finance.allowed_tools == ["mcp__hcm__query_financial_variance"]
    assert finance.payload_model is FinanceFindings
    assert not finance.needs_guard

    committer = adapters["committer"]
    assert isinstance(committer, SdkAgentAdapter)
    assert committer.role is Role.cxo
    assert committer.sub == "EMP-1001"
    assert committer.allowed_tools == ["mcp__hcm__commit_headcount_request"]
    assert committer.payload_model is CommitReceipt
    assert committer.needs_guard
    assert committer.server_url == SERVER_URL


def test_factory_rejects_unknown_mode() -> None:
    with pytest.raises(RuntimeError, match="unknown adapter mode"):
        build_adapters("offline", server_url=SERVER_URL, trace_id=TRACE_ID)


# -- committer permission decision (PRD §5.4 control 2) ---------------------


def committer_adapter() -> SdkAgentAdapter:
    adapter = make_live_adapters()["committer"]
    assert isinstance(adapter, SdkAgentAdapter)
    return adapter


def test_committer_denies_commit_when_guard_says_no() -> None:
    adapter = committer_adapter()
    calls: list[str] = []

    def guard(tool_name: str) -> tuple[bool, str]:
        calls.append(tool_name)
        return (False, "no approval recorded")

    adapter.set_commit_guard(guard)
    allowed, reason = adapter.decide_tool_permission("mcp__hcm__commit_headcount_request")
    assert not allowed
    assert reason == "no approval recorded"
    assert calls == ["mcp__hcm__commit_headcount_request"]


def test_committer_allows_commit_when_guard_approves() -> None:
    adapter = committer_adapter()
    adapter.set_commit_guard(lambda tool_name: (True, "approved by EMP-1001"))
    allowed, reason = adapter.decide_tool_permission("mcp__hcm__commit_headcount_request")
    assert allowed
    assert reason == "approved by EMP-1001"


def test_committer_denies_tools_outside_its_list_even_when_guard_approves() -> None:
    adapter = committer_adapter()
    adapter.set_commit_guard(lambda tool_name: (True, "approved"))
    allowed, reason = adapter.decide_tool_permission("mcp__hcm__get_employee_compensation")
    assert not allowed
    assert "not permitted" in reason


def test_committer_fails_closed_without_a_guard() -> None:
    adapter = committer_adapter()
    allowed, reason = adapter.decide_tool_permission("mcp__hcm__commit_headcount_request")
    assert not allowed
    assert reason == "commit guard not configured"


async def test_committer_allow_enforces_run_id_as_commit_idempotency_key() -> None:
    """Allowing a commit rewrites ``request.position_request_id`` to the run id.

    Exercises the actual ``can_use_tool`` callback wired into the options —
    SDK types only, no SDK network.
    """
    from claude_agent_sdk import PermissionResultAllow, ToolPermissionContext

    adapter = committer_adapter()
    adapter.set_commit_guard(lambda tool_name: (True, "approved by EMP-1001"))
    adapter.run_context_id = "run_20260723_1a2b3c"  # what handle() stores from task.context_id

    callback = adapter._build_options().can_use_tool
    assert callback is not None
    tool_input = {
        "request": {
            "position_request_id": "PR-HALLUCINATED-9",
            "job_profile": "Staff Software Engineer",
        }
    }
    result = await callback(
        "mcp__hcm__commit_headcount_request", tool_input, ToolPermissionContext()
    )

    assert isinstance(result, PermissionResultAllow)
    assert result.updated_input is not None
    assert result.updated_input["request"]["position_request_id"] == "run_20260723_1a2b3c"
    assert result.updated_input["request"]["job_profile"] == "Staff Software Engineer"
    # The model-supplied input dict itself is never mutated.
    assert tool_input["request"]["position_request_id"] == "PR-HALLUCINATED-9"


# -- JSON extraction --------------------------------------------------------


def test_extract_json_handles_clean_payload() -> None:
    assert extract_json_object('{"a": 1, "b": [2, 3]}') == {"a": 1, "b": [2, 3]}


def test_extract_json_strips_markdown_fences() -> None:
    text = '```json\n{"level_valid": true, "summary": "ok"}\n```'
    assert extract_json_object(text) == {"level_valid": True, "summary": "ok"}


def test_extract_json_ignores_surrounding_prose() -> None:
    text = 'Here is the verdict:\n{"ok": true, "nested": {"x": "}"}} — hope that helps!'
    assert extract_json_object(text) == {"ok": True, "nested": {"x": "}"}}


def test_extract_json_raises_when_no_object_present() -> None:
    with pytest.raises(ValueError):
        extract_json_object("no json here, sorry")


# -- MCP server subprocess lifecycle ----------------------------------------


def test_running_mcp_server_boots_serves_and_terminates(tmp_path: Path) -> None:
    with running_mcp_server(run_dir=tmp_path) as url:
        assert url.endswith("/mcp")
        base = url.removesuffix("/mcp")
        health = httpx.get(f"{base}/healthz", timeout=5.0)
        assert health.status_code == 200
        # The governed app is mounted: an unauthenticated call is rejected 401
        # and audited into the run directory via TELEMETRY_DIR.
        unauthenticated = httpx.post(url, timeout=5.0)
        assert unauthenticated.status_code == 401
    assert (tmp_path / "telemetry-server.jsonl").exists()
    with pytest.raises(httpx.TransportError):
        httpx.get(f"{base}/healthz", timeout=2.0)
