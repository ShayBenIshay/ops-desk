"""Where trace events go: memory (tests) or append-only JSONL files (one per UTC day)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Protocol

from opsdesk.tracing.events import TraceEvent


class Sink(Protocol):
    def write(self, event: TraceEvent) -> None: ...


class MemorySink:
    def __init__(self) -> None:
        self.events: list[TraceEvent] = []
        self._lock = threading.Lock()

    def write(self, event: TraceEvent) -> None:
        with self._lock:
            self.events.append(event)


class JsonlSink:
    def __init__(self, directory: Path | str):
        self.directory = Path(directory)
        self._lock = threading.Lock()

    def write(self, event: TraceEvent) -> None:
        line = event.model_dump_json() + "\n"
        with self._lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            path = self.directory / f"{event.ts[:10]}.trace.jsonl"
            with path.open("a", encoding="utf-8") as f:
                f.write(line)


def read_events(directory: Path | str, trace_id: str | None = None) -> list[TraceEvent]:
    """Read events from every trace file; malformed lines (e.g. a torn write) are skipped."""
    events: list[TraceEvent] = []
    for path in sorted(Path(directory).glob("*.trace.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                event = TraceEvent.model_validate_json(line)
            except ValueError:
                continue
            if trace_id is None or event.trace_id == trace_id:
                events.append(event)
    return events
