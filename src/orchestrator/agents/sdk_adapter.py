"""Live Claude Agent SDK adapter behind the ``AgentAdapter`` seam.

This module stays importable without ``claude_agent_sdk``: the SDK is
lazy-imported inside ``handle()`` so CI environments exercise the wiring
(prompt composition, permission decisions, JSON extraction) with zero SDK
involvement.

Permission model (verified against claude-agent-sdk 0.2.126, bundled CLI
2.1.218):

* **Non-guarded agents** run with ``permission_mode="dontAsk"`` plus
  ``allowed_tools`` naming exactly the MCP tools the agent may call. This is
  the least-permissive mode that runs headlessly: listed tools are
  pre-approved (they never reach a prompt), and any other tool call is denied
  immediately instead of hanging on an interactive prompt that cannot appear.
  ``bypassPermissions`` was rejected because it approves *everything*;
  ``acceptEdits`` only covers file edits and leaves MCP calls at "ask";
  plain ``default`` differs from ``dontAsk`` only in how unlisted tools fail,
  and ``dontAsk`` makes that denial deterministic.
* **The guarded committer**'s allow result also enforces the commit
  idempotency key deterministically: ``request.position_request_id`` is
  rewritten to the run id (the task ``context_id``) via
  ``PermissionResultAllow(updated_input=...)``, so even a hallucinated id on
  the validation-retry re-invocation dedups server-side to one ledger row.
  The prompt instruction to use the run id stays as belt and suspenders.
* **The guarded committer** runs with ``permission_mode="default"`` and an
  *empty* ``allowed_tools`` option so every tool call evaluates to "ask" and
  is routed to the SDK ``can_use_tool`` callback — listing a tool in
  ``allowed_tools`` would shadow the callback (the SDK emits
  ``CanUseToolShadowedWarning`` for exactly this). The callback consults the
  engine-provided commit guard (PRD §5.4 control 2: no approval artifact on
  disk, no commit). ``can_use_tool`` requires a streaming-mode prompt — the
  SDK raises ``ValueError`` on a plain string — so the guarded path sends the
  prompt as a one-item async generator and registers a no-op ``PreToolUse``
  hook so the control-protocol channel stays open for the permission round
  trip.

Every agent also gets ``tools=[]`` (no built-in Bash/Read/etc.),
``setting_sources=[]`` and ``strict_mcp_config=True`` (never inherit local
user config or MCP servers), and a per-call short-TTL JWT minted for its
role.
"""

import copy
import json
import time
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ValidationError

from core.identity import Role
from core.tokens.issuer import mint
from orchestrator.agents.base import TurnUsage
from orchestrator.protocols.a2a_schema import (
    A2AEnvelope,
    Artifact,
    DataPart,
    TextPart,
    make_data_part,
)
from telemetry.context import current_trace_id, get_parent_span_id

MAX_TURNS = 12
_TOKEN_TTL_SECONDS = 900
MCP_SERVER_NAME = "hcm"
COMMIT_TOOL_NAME = f"mcp__{MCP_SERVER_NAME}__commit_headcount_request"

CommitGuard = Callable[[str], tuple[bool, str]]


def extract_json_object(text: str) -> dict[str, Any]:
    """Extract and parse the first top-level JSON object in ``text``.

    Tolerates markdown fences and surrounding prose by scanning for the first
    balanced ``{...}`` block (string- and escape-aware). Raises ``ValueError``
    (or ``json.JSONDecodeError``, its subclass) when no parseable object is
    found.
    """
    start = -1
    depth = 0
    in_string = False
    escaped = False
    for index, char in enumerate(text):
        if start == -1:
            if char == "{":
                start = index
                depth = 1
            continue
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                parsed = json.loads(text[start : index + 1])
                if not isinstance(parsed, dict):  # pragma: no cover - "{" implies dict
                    raise ValueError("extracted JSON is not an object")
                return parsed
    raise ValueError("no JSON object found in model output")


class SdkAgentAdapter:
    """One live SDK-backed agent: task_request in, validated task_result out."""

    def __init__(
        self,
        name: str,
        role: Role,
        sub: str,
        system_prompt: str,
        allowed_tools: list[str],
        server_url: str,
        trace_id: str,
        payload_model: type[BaseModel],
        model: str | None = None,
        needs_guard: bool = False,
    ) -> None:
        self.name = name
        self.role = role
        self.sub = sub
        self.system_prompt = system_prompt
        self.allowed_tools = list(allowed_tools)
        self.server_url = server_url
        self.trace_id = trace_id
        self.payload_model = payload_model
        self.model = model
        self.needs_guard = needs_guard
        self._guard: CommitGuard | None = None
        self.run_context_id: str | None = None

    # -- commit guard (engine duck-types this before delegating a commit) ----

    def set_commit_guard(self, guard: CommitGuard) -> None:
        """Store the per-tool-call guard the ``can_use_tool`` callback consults."""
        self._guard = guard

    def decide_tool_permission(self, tool_name: str) -> tuple[bool, str]:
        """Pure-Python permission decision behind ``can_use_tool`` (testable offline).

        Fails closed: tools outside this agent's declared list are denied, and
        a guarded adapter with no guard installed denies everything.
        """
        if tool_name not in self.allowed_tools:
            return (False, f"tool '{tool_name}' is not permitted for agent '{self.name}'")
        if not self.needs_guard:
            return (True, "tool pre-approved for this agent")
        if self._guard is None:
            return (False, "commit guard not configured")
        return self._guard(tool_name)

    def _enforced_commit_input(
        self, tool_name: str, input_data: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Full tool input with ``request.position_request_id`` pinned to the run id.

        The commit idempotency key must be deterministic — the run id stored
        from the task ``context_id`` — never whatever the model produced.
        Returns ``None`` when no rewrite applies: not the commit tool, no
        stored run id, or a request shape the server rejects anyway.
        """
        if tool_name != COMMIT_TOOL_NAME or self.run_context_id is None:
            return None
        if not isinstance(input_data.get("request"), dict):
            return None
        updated = copy.deepcopy(input_data)
        updated["request"]["position_request_id"] = self.run_context_id
        return updated

    # -- prompt composition ---------------------------------------------------

    def _compose_prompt(self, envelope: A2AEnvelope) -> str:
        """Render the latest task message: goal text + labeled DataParts + context id."""
        task = envelope.task
        lines = [f"context_id: {task.context_id}"]
        parts = task.history[-1].parts if task.history else []
        for part in parts:
            if isinstance(part, TextPart):
                lines.append(f"goal: {part.text}")
            elif isinstance(part, DataPart):
                lines.append(f"{part.schema_name}: {json.dumps(part.data, separators=(',', ':'))}")
        return "\n".join(lines)

    # -- SDK plumbing ---------------------------------------------------------

    def _active_trace_id(self) -> str:
        """Prefer the ambient trace (set by the engine per run) over the wired one."""
        return current_trace_id.get() or self.trace_id

    def _build_options(self) -> Any:
        """Construct ``ClaudeAgentOptions`` per the permission model above."""
        from claude_agent_sdk import ClaudeAgentOptions, HookMatcher

        mcp_servers: dict[str, Any] = {}
        if self.allowed_tools:
            token = mint(self.role, self.sub, ttl_seconds=_TOKEN_TTL_SECONDS)
            headers = {
                "Authorization": f"Bearer {token}",
                "X-Trace-Id": self._active_trace_id(),
            }
            parent_span_id = get_parent_span_id()
            if parent_span_id is not None:
                # The engine sets the agent-turn span id as ambient parent
                # before delegating; the server parents its tool_spans to it.
                headers["X-Span-Id"] = parent_span_id
            mcp_servers[MCP_SERVER_NAME] = {
                "type": "http",
                "url": self.server_url,
                "headers": headers,
            }

        extra: dict[str, Any] = {}
        if self.needs_guard:

            async def _can_use_tool(
                tool_name: str, input_data: dict[str, Any], context: Any
            ) -> Any:
                from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

                allowed, reason = self.decide_tool_permission(tool_name)
                if allowed:
                    return PermissionResultAllow(
                        updated_input=self._enforced_commit_input(tool_name, input_data)
                    )
                return PermissionResultDeny(message=reason)

            async def _noop_pre_tool_use(
                input_data: Any, tool_use_id: str | None, context: Any
            ) -> Any:
                return {}

            extra["permission_mode"] = "default"
            extra["allowed_tools"] = []
            extra["can_use_tool"] = _can_use_tool
            extra["hooks"] = {"PreToolUse": [HookMatcher(matcher=None, hooks=[_noop_pre_tool_use])]}
        else:
            extra["permission_mode"] = "dontAsk"
            extra["allowed_tools"] = list(self.allowed_tools)

        return ClaudeAgentOptions(
            system_prompt=self.system_prompt,
            mcp_servers=mcp_servers,
            strict_mcp_config=True,
            setting_sources=[],
            tools=[],
            max_turns=MAX_TURNS,
            model=self.model,
            **extra,
        )

    async def _run_query(self, prompt_text: str) -> tuple[str, dict[str, Any]]:
        """One SDK query; returns (final text, raw usage numbers for TurnUsage)."""
        from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolUseBlock, query

        options = self._build_options()
        prompt: Any = prompt_text
        if self.needs_guard:
            # can_use_tool requires streaming mode: one-item async generator.
            async def _stream() -> Any:
                yield {"type": "user", "message": {"role": "user", "content": prompt_text}}

            prompt = _stream()

        num_tool_calls = 0
        model_name: str | None = None
        assistant_text = ""
        result: Any = None
        async for message in query(prompt=prompt, options=options):
            if isinstance(message, AssistantMessage):
                model_name = message.model
                blocks_text = "".join(
                    block.text for block in message.content if isinstance(block, TextBlock)
                )
                if blocks_text:
                    assistant_text = blocks_text
                num_tool_calls += sum(
                    1 for block in message.content if isinstance(block, ToolUseBlock)
                )
            elif isinstance(message, ResultMessage):
                result = message

        if result is None:
            raise RuntimeError(f"{self.name} query produced no ResultMessage")
        usage: dict[str, Any] = result.usage or {}
        text = result.result if isinstance(result.result, str) and result.result else assistant_text
        return text, {
            "model": model_name,
            "input_tokens": int(usage.get("input_tokens", 0)),
            "output_tokens": int(usage.get("output_tokens", 0)),
            "cache_read_tokens": int(usage.get("cache_read_input_tokens", 0)),
            "cache_write_tokens": int(usage.get("cache_creation_input_tokens", 0)),
            "cost_usd": float(result.total_cost_usd or 0.0),
            "num_model_turns": int(result.num_turns),
            "num_tool_calls": num_tool_calls,
            "stop_reason": str(result.subtype),
        }

    # -- AgentAdapter protocol ------------------------------------------------

    async def handle(self, envelope: A2AEnvelope) -> tuple[A2AEnvelope, TurnUsage]:
        """Run the agent for one task_request; validate output, retry once, account."""
        self.run_context_id = envelope.task.context_id
        prompt_text = self._compose_prompt(envelope)
        started = time.perf_counter()

        text, first = await self._run_query(prompt_text)
        attempts = [first]
        payload: BaseModel | None = None
        try:
            payload = self.payload_model.model_validate(extract_json_object(text))
        except (ValueError, ValidationError) as exc:
            # One retry: a fresh query whose prompt carries the previous output
            # and the validation errors (query() is stateless; there is no
            # cheaper same-session continuation for a one-shot run).
            retry_prompt = (
                f"{prompt_text}\n\n"
                f"Your previous response was not a valid {self.payload_model.__name__} "
                f"JSON object.\nPrevious response:\n{text}\n"
                f"Validation errors:\n{exc}\n"
                f"Respond again with ONLY the corrected JSON object — no fences, no prose."
            )
            text, second = await self._run_query(retry_prompt)
            attempts.append(second)
            try:
                payload = self.payload_model.model_validate(extract_json_object(text))
            except (ValueError, ValidationError) as retry_exc:
                raise RuntimeError(
                    f"{self.name} returned an invalid {self.payload_model.__name__} "
                    f"payload after one retry"
                ) from retry_exc

        latency_ms = (time.perf_counter() - started) * 1000
        last = attempts[-1]
        usage = TurnUsage(
            model=last["model"] or self.model or "unknown",
            input_tokens=sum(a["input_tokens"] for a in attempts),
            output_tokens=sum(a["output_tokens"] for a in attempts),
            cache_read_tokens=sum(a["cache_read_tokens"] for a in attempts),
            cache_write_tokens=sum(a["cache_write_tokens"] for a in attempts),
            cost_usd=sum(a["cost_usd"] for a in attempts),
            num_model_turns=sum(a["num_model_turns"] for a in attempts),
            latency_ms=round(latency_ms, 3),
            num_tool_calls=sum(a["num_tool_calls"] for a in attempts),
            stop_reason=last["stop_reason"],
        )

        task = envelope.task.model_copy(deep=True)
        task.artifacts.append(Artifact(name=f"{self.name}_result", parts=[make_data_part(payload)]))
        result_envelope = A2AEnvelope(
            sender=self.name, recipient="engine", kind="task_result", task=task
        )
        return result_envelope, usage
