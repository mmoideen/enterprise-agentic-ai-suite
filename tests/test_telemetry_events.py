"""Contract tests: frozen event schemas, trace-context helpers, and fixture validity."""

import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from telemetry.context import (
    current_parent_span_id,
    current_trace_id,
    get_parent_span_id,
    get_trace_id_or_new,
    new_span_id,
    new_trace_id,
    now_ts,
    parse_ts,
    set_parent_span_id,
    set_trace_id,
)
from telemetry.events import (
    EVENT_ADAPTER,
    AgentTurnEvent,
    ToolSpanEvent,
    event_from_json_line,
    event_to_json_line,
)

FIXTURES = Path(__file__).parent / "fixtures" / "telemetry"
FIXTURE_FILES = sorted(FIXTURES.glob("run_*/telemetry-*.jsonl"))

TRACE_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
SPAN_ID_PATTERN = re.compile(r"^[0-9a-f]{16}$")
TS_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


def make_tool_span() -> ToolSpanEvent:
    return ToolSpanEvent(
        trace_id=new_trace_id(),
        span_id=new_span_id(),
        parent_span_id=new_span_id(),
        ts=now_ts(),
        caller_sub="EMP-1002",
        caller_role="hr_partner",
        tool_name="get_compensation_grade",
        authz_decision="allow",
        redacted_fields=["ssn"],
        latency_ms=38.7,
        request_bytes=184,
        response_bytes=412,
        transport="streamable_http",
        session_id="5b8e2f01c6d34a7896e1b0f4d2a8c531",
    )


def make_agent_turn() -> AgentTurnEvent:
    return AgentTurnEvent(
        trace_id=new_trace_id(),
        span_id=new_span_id(),
        ts=now_ts(),
        run_id="run_alpha",
        workflow="headcount_approval",
        agent_name="hr_specialist",
        model="claude-sonnet-4-5",
        task_index=1,
        num_model_turns=3,
        input_tokens=3400,
        output_tokens=610,
        cache_read_tokens=2600,
        cache_write_tokens=0,
        cost_usd=0.0201,
        latency_ms=8100.0,
        num_tool_calls=2,
        stop_reason="end_turn",
    )


# --- event round-trips and discriminated-union behavior -----------------------


def test_tool_span_round_trip() -> None:
    event = make_tool_span()
    parsed = event_from_json_line(event_to_json_line(event))
    assert isinstance(parsed, ToolSpanEvent)
    assert parsed == event


def test_agent_turn_round_trip() -> None:
    event = make_agent_turn()
    parsed = event_from_json_line(event_to_json_line(event))
    assert isinstance(parsed, AgentTurnEvent)
    assert parsed == event


def test_discriminator_picks_class_by_event_type() -> None:
    tool_line = event_to_json_line(make_tool_span())
    agent_line = event_to_json_line(make_agent_turn())
    assert json.loads(tool_line)["event_type"] == "tool_span"
    assert json.loads(agent_line)["event_type"] == "agent_turn"
    assert type(event_from_json_line(tool_line)) is ToolSpanEvent
    assert type(event_from_json_line(agent_line)) is AgentTurnEvent


def test_invalid_trace_id_length_rejected() -> None:
    payload = json.loads(event_to_json_line(make_tool_span()))
    payload["trace_id"] = "abc123"  # not 32-hex
    with pytest.raises(ValidationError):
        event_from_json_line(json.dumps(payload))


def test_unknown_event_type_rejected() -> None:
    payload = json.loads(event_to_json_line(make_agent_turn()))
    payload["event_type"] = "mystery_event"
    with pytest.raises(ValidationError):
        event_from_json_line(json.dumps(payload))


# --- context helpers ----------------------------------------------------------


def test_new_ids_match_frozen_field_regexes() -> None:
    for _ in range(20):
        assert TRACE_ID_PATTERN.fullmatch(new_trace_id())
        assert SPAN_ID_PATTERN.fullmatch(new_span_id())


def test_now_ts_format() -> None:
    for _ in range(5):
        assert TS_PATTERN.fullmatch(now_ts())


def test_parse_ts_round_trip() -> None:
    ts = now_ts()
    parsed = parse_ts(ts)
    offset = parsed.utcoffset()
    assert parsed.tzinfo is not None
    assert offset is not None and offset.total_seconds() == 0
    assert parsed.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z" == ts


def test_parse_ts_known_value() -> None:
    assert parse_ts("2026-07-23T14:03:22.114Z") == datetime(
        2026, 7, 23, 14, 3, 22, 114000, tzinfo=UTC
    )


@pytest.fixture
def clean_trace_context() -> Iterator[None]:
    trace_token = current_trace_id.set(None)
    parent_token = current_parent_span_id.set(None)
    yield
    current_trace_id.reset(trace_token)
    current_parent_span_id.reset(parent_token)


def test_get_trace_id_or_new_generates_and_pins(clean_trace_context: None) -> None:
    generated = get_trace_id_or_new()
    assert TRACE_ID_PATTERN.fullmatch(generated)
    assert get_trace_id_or_new() == generated  # sticky once generated
    assert current_trace_id.get() == generated


def test_set_trace_id_wins_over_generation(clean_trace_context: None) -> None:
    set_trace_id("7f2c9a41d3e84b06a1c5f08e9b2d4a63")
    assert get_trace_id_or_new() == "7f2c9a41d3e84b06a1c5f08e9b2d4a63"


def test_parent_span_helpers(clean_trace_context: None) -> None:
    assert get_parent_span_id() is None
    set_parent_span_id("b3d1f7a92c4e6805")
    assert get_parent_span_id() == "b3d1f7a92c4e6805"
    set_parent_span_id(None)
    assert get_parent_span_id() is None


# --- hand-authored fixtures validate against the frozen contract --------------


def test_fixture_corpus_present() -> None:
    names = sorted(f"{path.parent.name}/{path.name}" for path in FIXTURE_FILES)
    assert names == [
        "run_alpha/telemetry-agents.jsonl",
        "run_alpha/telemetry-server.jsonl",
        "run_beta/telemetry-agents.jsonl",
        "run_beta/telemetry-server.jsonl",
    ]


@pytest.mark.parametrize("path", FIXTURE_FILES, ids=lambda p: f"{p.parent.name}-{p.name}")
def test_every_fixture_line_validates_against_event_adapter(path: Path) -> None:
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert lines, f"fixture file {path} is empty"
    for line in lines:
        EVENT_ADAPTER.validate_json(line)  # raises ValidationError on any contract drift
