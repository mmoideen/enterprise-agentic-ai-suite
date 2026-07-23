"""Tolerant JSONL parsing: per-process telemetry files → merged ``RunRecord``s.

Module 3 consumes recorded runs offline, so the parser must survive the mess
real log directories accumulate: truncated lines, partial writes, foreign
files. Malformed lines are *counted*, never fatal (blank lines are skipped
silently). Merged events are sorted by ``ts`` — the fixed-width timestamp
format (see ``telemetry.context``) makes lexicographic order chronological.
"""

from collections import Counter
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError

from telemetry.events import (
    AgentTurnEvent,
    TelemetryEvent,
    ToolSpanEvent,
    event_from_json_line,
)

TELEMETRY_GLOB = "telemetry-*.jsonl"


def parse_jsonl_file(path: Path) -> tuple[list[TelemetryEvent], int]:
    """Parse one JSONL file into validated events plus a malformed-line count.

    ``pydantic.ValidationError`` covers both broken JSON and schema mismatches
    (``EVENT_ADAPTER.validate_json`` parses the JSON itself); each bad line
    increments the count. Blank lines are skipped and not counted. Files are
    read as ``utf-8-sig`` so a byte-order mark (e.g. from a Windows editor)
    cannot turn the first — otherwise valid — line into a malformed one.
    """
    events: list[TelemetryEvent] = []
    malformed = 0
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        try:
            events.append(event_from_json_line(line))
        except ValidationError:
            malformed += 1
    return events, malformed


class RunRecord(BaseModel):
    """All telemetry for one run, merged across its per-process files."""

    run_id: str
    run_dir: Path | None = None
    events: list[TelemetryEvent] = Field(default_factory=list)
    malformed_lines: int = 0

    @property
    def tool_spans(self) -> list[ToolSpanEvent]:
        """Module 1 (MCP server) events, in timestamp order."""
        return [event for event in self.events if isinstance(event, ToolSpanEvent)]

    @property
    def agent_turns(self) -> list[AgentTurnEvent]:
        """Module 2 (agent runtime) events, in timestamp order."""
        return [event for event in self.events if isinstance(event, AgentTurnEvent)]

    @property
    def trace_ids(self) -> set[str]:
        """Distinct trace ids seen in this run (normally exactly one)."""
        return {event.trace_id for event in self.events}


def _telemetry_files(directory: Path) -> list[Path]:
    """Regular files in ``directory`` matching the telemetry glob, sorted.

    A *directory* whose name happens to match (or any other non-file entry)
    is a foreign artifact, not a telemetry stream — reading it would raise
    ``IsADirectoryError``, and this parser's contract is to survive messy
    log directories, so such entries are skipped.
    """
    return sorted(path for path in directory.glob(TELEMETRY_GLOB) if path.is_file())


def _resolve_run_id(events: list[TelemetryEvent], run_dir: Path) -> str:
    """Most common ``run_id`` among agent turns, else the directory name.

    ``tool_span`` events carry no ``run_id`` (the server only knows the
    trace), so the agent side is authoritative; a run with no agent events
    falls back to its directory name.
    """
    counts = Counter(event.run_id for event in events if isinstance(event, AgentTurnEvent))
    if counts:
        return counts.most_common(1)[0][0]
    return run_dir.name


def parse_run_dir(run_dir: Path) -> RunRecord:
    """Merge every ``telemetry-*.jsonl`` in ``run_dir`` into one ``RunRecord``."""
    events: list[TelemetryEvent] = []
    malformed = 0
    for path in _telemetry_files(run_dir):
        file_events, file_malformed = parse_jsonl_file(path)
        events.extend(file_events)
        malformed += file_malformed
    events.sort(key=lambda event: event.ts)
    return RunRecord(
        run_id=_resolve_run_id(events, run_dir),
        run_dir=run_dir,
        events=events,
        malformed_lines=malformed,
    )


def parse_runs_root(root: Path) -> list[RunRecord]:
    """Parse a directory of runs (or a single run directory) into records.

    If ``root`` itself contains telemetry files it is treated as one run;
    otherwise each child directory containing telemetry files is a run.
    Child directories without telemetry files are ignored. Records are
    sorted by ``run_id``.
    """
    if _telemetry_files(root):
        return [parse_run_dir(root)]
    records = [
        parse_run_dir(child)
        for child in sorted(root.iterdir())
        if child.is_dir() and _telemetry_files(child)
    ]
    return sorted(records, key=lambda record: record.run_id)
