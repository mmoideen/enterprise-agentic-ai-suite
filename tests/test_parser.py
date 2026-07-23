"""Parser and writer tests over the hand-authored contract-example fixtures."""

from pathlib import Path

from telemetry.context import new_span_id, new_trace_id, now_ts
from telemetry.events import AgentTurnEvent, ToolSpanEvent, event_to_json_line
from telemetry.parser import parse_jsonl_file, parse_run_dir, parse_runs_root
from telemetry.writer import TelemetryWriter, writer_for_run

FIXTURES = Path(__file__).parent / "fixtures" / "telemetry"


def make_tool_span() -> ToolSpanEvent:
    return ToolSpanEvent(
        trace_id=new_trace_id(),
        span_id=new_span_id(),
        ts=now_ts(),
        caller_sub="EMP-1002",
        caller_role="hr_partner",
        tool_name="get_compensation_grade",
        authz_decision="allow",
        latency_ms=38.7,
        request_bytes=184,
        response_bytes=412,
        transport="streamable_http",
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
        cost_usd=0.0201,
        latency_ms=8100.0,
        num_tool_calls=2,
        stop_reason="end_turn",
    )


# --- parse_run_dir ------------------------------------------------------------


def test_parse_run_alpha_shape() -> None:
    record = parse_run_dir(FIXTURES / "run_alpha")
    assert record.run_id == "run_alpha"
    assert record.run_dir == FIXTURES / "run_alpha"
    assert len(record.agent_turns) == 3
    assert len(record.tool_spans) == 5
    assert len(record.events) == 8
    assert record.malformed_lines == 0
    assert record.trace_ids == {"7f2c9a41d3e84b06a1c5f08e9b2d4a63"}


def test_parse_run_dir_merges_files_in_chronological_order() -> None:
    record = parse_run_dir(FIXTURES / "run_alpha")
    ts_values = [event.ts for event in record.events]
    assert ts_values == sorted(ts_values)
    # The two per-process files interleave into one story:
    # orchestrator turn, 2 HR tool calls, HR turn, 3 finance tool calls, finance turn.
    assert [event.event_type for event in record.events] == [
        "agent_turn",
        "tool_span",
        "tool_span",
        "agent_turn",
        "tool_span",
        "tool_span",
        "tool_span",
        "agent_turn",
    ]


# --- malformed-line tolerance -------------------------------------------------


def test_garbage_and_blank_lines(tmp_path: Path) -> None:
    path = tmp_path / "telemetry-agents.jsonl"
    valid_line = event_to_json_line(make_agent_turn())
    path.write_text(valid_line + "\n{this is not json\n\n", encoding="utf-8")
    events, malformed = parse_jsonl_file(path)
    assert len(events) == 1
    assert malformed == 1  # blank line skipped, not counted


def test_schema_mismatch_counts_as_malformed(tmp_path: Path) -> None:
    path = tmp_path / "telemetry-server.jsonl"
    path.write_text('{"event_type": "tool_span", "trace_id": "nope"}\n', encoding="utf-8")
    events, malformed = parse_jsonl_file(path)
    assert events == []
    assert malformed == 1


def test_hostile_run_dir_artifacts_do_not_crash(tmp_path: Path) -> None:
    """A stray directory matching the glob, a 0-byte file, and a BOM-prefixed
    file must all be survived: the directory is skipped (previously raised
    ``IsADirectoryError``), the empty file contributes nothing, and the BOM is
    stripped so its valid event parses instead of counting as malformed."""
    run_dir = tmp_path / "run_hostile"
    run_dir.mkdir()
    (run_dir / "telemetry-x.jsonl").mkdir()  # directory, not a file
    (run_dir / "telemetry-empty.jsonl").write_bytes(b"")
    valid_line = event_to_json_line(make_agent_turn())
    (run_dir / "telemetry-bom.jsonl").write_bytes(
        b"\xef\xbb\xbf" + valid_line.encode("utf-8") + b"\n"
    )

    record = parse_run_dir(run_dir)
    assert len(record.events) == 1
    assert record.malformed_lines == 0

    # The same artifacts must not crash (or hijack) the runs-root scan either.
    records = parse_runs_root(tmp_path)
    assert [r.run_id for r in records] == ["run_alpha"]  # make_agent_turn's run_id
    assert len(records[0].events) == 1


# --- parse_runs_root ----------------------------------------------------------


def test_parse_runs_root_finds_both_runs_sorted() -> None:
    records = parse_runs_root(FIXTURES)
    assert [record.run_id for record in records] == ["run_alpha", "run_beta"]


def test_parse_runs_root_on_single_run_dir() -> None:
    records = parse_runs_root(FIXTURES / "run_beta")
    assert len(records) == 1
    assert records[0].run_id == "run_beta"
    assert len(records[0].events) == 7


def test_parse_runs_root_ignores_dirs_without_telemetry(tmp_path: Path) -> None:
    (tmp_path / "notes").mkdir()  # no telemetry files: ignored
    (tmp_path / "stray.txt").write_text("not a run", encoding="utf-8")
    writer = writer_for_run(tmp_path / "run_gamma", kind="server")
    writer.emit(make_tool_span())
    records = parse_runs_root(tmp_path)
    # Only tool spans present, so run_id falls back to the directory name.
    assert [record.run_id for record in records] == ["run_gamma"]


# --- writer -------------------------------------------------------------------


def test_writer_for_run_naming_and_parent_creation(tmp_path: Path) -> None:
    run_dir = tmp_path / "deep" / "run_delta"
    server_writer = writer_for_run(run_dir, kind="server")
    agents_writer = writer_for_run(run_dir, kind="agents")
    assert server_writer.path == run_dir / "telemetry-server.jsonl"
    assert agents_writer.path == run_dir / "telemetry-agents.jsonl"
    assert run_dir.is_dir()  # parent dirs created eagerly


def test_writer_appends_and_round_trips(tmp_path: Path) -> None:
    writer = TelemetryWriter(tmp_path / "run_epsilon" / "telemetry-server.jsonl")
    first = make_tool_span()
    second = make_tool_span()
    writer.emit(first)
    writer.emit(second)  # append mode: second emit must not clobber the first
    events, malformed = parse_jsonl_file(writer.path)
    assert malformed == 0
    assert events == [first, second]
