"""Append-only JSONL writer for telemetry events (PRD §3.4).

Per-process files (``telemetry-server.jsonl`` from Module 1,
``telemetry-agents.jsonl`` from Module 2) prevent interleaved writes without
locks; the parser merges the streams by timestamp. Each ``emit`` opens the
file in append mode and closes it again — durable after every event, and safe
under the one-writer-per-file convention.
"""

from pathlib import Path
from typing import Literal

from telemetry.events import AgentTurnEvent, ToolSpanEvent, event_to_json_line


class TelemetryWriter:
    """Writes one validated event per line to a single JSONL file."""

    def __init__(self, path: Path) -> None:
        self._path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def path(self) -> Path:
        """Destination JSONL file."""
        return self._path

    def emit(self, event: ToolSpanEvent | AgentTurnEvent) -> None:
        """Append ``event`` as one JSON line (open-append-close per call)."""
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(event_to_json_line(event) + "\n")


def writer_for_run(run_dir: Path, kind: Literal["server", "agents"]) -> TelemetryWriter:
    """Writer for the conventional per-process file inside ``run_dir``."""
    return TelemetryWriter(run_dir / f"telemetry-{kind}.jsonl")
