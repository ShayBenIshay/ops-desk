"""Live stage output: written while a run happens, read by another process (the dashboard).

``StageEmitter`` is a tracer observer. For each span start and end it appends one ``StageEvent``
line to ``<trace dir>/live/<trace id>.stage.jsonl`` (text-free, pruned after a day). When the
``stage.text`` setting is on it also appends ``Say`` lines (the question a run was given and the
answer it gave) to ``<trace dir>/transcripts/<trace id>.say.jsonl`` (kept like traces). Both files
take their ``i`` from one per-run counter under one lock, so the combined sequence is gapless and a
reader can show a run strictly in order. The trace files themselves are unchanged.

One process writes a given run; readers never write. The emitter can never fail or slow a run:
every error is swallowed, and after a few failures in a row it stops trying.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path
from typing import Any

from opsdesk.tracing.events import TraceEvent
from opsdesk.tracing.stage_events import (
    ID,
    StageEvent,
    _id,
    end_specs,
    end_stamp,
    start_spec,
)
from opsdesk.tracing.stage_text import Say

log = logging.getLogger("opsdesk.tracing")

SUFFIX = ".stage.jsonl"
SAY_SUFFIX = ".say.jsonl"
MAX_FAILURES = 3
KEEP_NEWEST = 50
MAX_AGE_S = 24 * 3600

_ID = re.compile(ID)


def live_dir(trace_dir: Path | str) -> Path:
    return Path(trace_dir) / "live"


def transcripts_dir(trace_dir: Path | str) -> Path:
    return Path(trace_dir) / "transcripts"


def prune(directory: Path | str, *, max_age_s: float = MAX_AGE_S, keep: int = KEEP_NEWEST) -> None:
    """Delete live files older than ``max_age_s``, then all but the ``keep`` newest. No raise."""
    files = []
    try:
        for path in Path(directory).glob(f"*{SUFFIX}"):
            try:
                files.append((path.stat().st_mtime, path))
            except OSError:
                continue
    except OSError:
        return
    files.sort(key=lambda item: item[0], reverse=True)
    cutoff = time.time() - max_age_s
    for rank, (mtime, path) in enumerate(files):
        if mtime < cutoff or rank >= keep:
            try:
                path.unlink()
            except OSError:  # e.g. open in another process on Windows: leave it for next time
                pass


class _Run:
    """What the emitter remembers about a run while it is open."""

    def __init__(self) -> None:
        self.agents: dict[str, str] = {}  # span id -> agent, to know who a nested run was asked by
        self.askers: dict[str, str] = {}  # request span id -> who asked it


class StageEmitter:
    """Tracer observer. ``directory`` is the live events folder (None: no live events);
    ``text_directory`` is the transcript folder (None: the text channel is off)."""

    def __init__(
        self, directory: Path | str | None, text_directory: Path | str | None = None
    ) -> None:
        self.directory = Path(directory) if directory is not None else None
        self.text_directory = Path(text_directory) if text_directory is not None else None
        self.disabled = False
        self._lock = threading.Lock()
        self._next: dict[str, int] = {}  # trace id -> next index, for runs still open
        self._runs: dict[str, _Run] = {}
        self._failures = 0
        if self.directory is not None:
            prune(self.directory)

    def open_runs(self) -> int:
        with self._lock:
            return len(self._next)

    def remembered_runs(self) -> int:
        with self._lock:
            return len(self._runs)

    # --- SpanObserver -------------------------------------------------------------------------

    def on_start(self, span: Any) -> None:
        if self.disabled:
            return
        with self._lock:
            run = self._runs.setdefault(span.trace_id, _Run())
            run.agents[span.span_id] = span.agent
        if span.kind == "request" and self.text_directory is not None:
            text = getattr(span, "stage_text", None)
            if text is not None:
                asker = "you" if span.parent_span_id is None else self._agent_of(span)
                with self._lock:
                    self._runs[span.trace_id].askers[span.span_id] = asker
                # Written BEFORE run_start: a reader that can see the run has its question.
                self._say("ask", span, speaker=asker, to=span.agent, text=text)
        spec = start_spec(span.kind, span.name)
        if spec is None:
            return
        self._write(
            spec[0],
            spec[1],
            trace=span.trace_id,
            span=span.span_id,
            parent=span.parent_span_id,
            ts=span.ts,
            agent=span.agent,
        )

    def on_end(self, event: TraceEvent, span: Any = None) -> None:
        if self.disabled:
            return
        if event.kind == "request" and span is not None and self.text_directory is not None:
            answer = getattr(span, "stage_answer", None)
            if answer is not None:
                with self._lock:
                    run = self._runs.get(event.trace_id)
                    asker = run.askers.get(event.span_id, "unknown") if run else "unknown"
                # Written BEFORE run_end, for the same reason.
                self._say("answer", span, speaker=event.agent, to=asker, text=answer)
        for kind, extra in end_specs(event):
            self._write(
                kind,
                extra,
                trace=event.trace_id,
                span=event.span_id,
                parent=event.parent_span_id,
                ts=end_stamp(event.ts, event.latency_ms),
                agent=event.agent,
            )
        if event.kind == "request" and event.parent_span_id is None:
            with self._lock:
                self._runs.pop(event.trace_id, None)

    def _agent_of(self, span: Any) -> str:
        with self._lock:
            run = self._runs.get(span.trace_id)
            return run.agents.get(span.parent_span_id, "unknown") if run else "unknown"

    # --- writing ------------------------------------------------------------------------------

    def _write(self, kind: str, extra: dict[str, Any], **common: Any) -> None:
        with self._lock:  # one lock covers the index and the append: file order = index order
            if self.disabled:
                return
            trace = _id(common.get("trace"))
            index = self._next.get(trace, 0)
            event = StageEvent.make(index, kind, **common, **extra)
            self._next[trace] = index + 1
            ok = self._persist(self.directory, f"{trace}{SUFFIX}", event.model_dump_json())
            if not ok:
                self._next[trace] = index  # give the index back: no gap
            if kind == "run_end" and event.parent is None:
                self._next.pop(trace, None)

    def _say(self, kind: str, span: Any, **raw: Any) -> None:
        with self._lock:
            if self.disabled:
                return
            trace = _id(span.trace_id)
            index = self._next.get(trace, 0)
            say = Say.make(index, kind, trace=span.trace_id, span=span.span_id, ts=span.ts, **raw)
            self._next[trace] = index + 1
            if not self._persist(
                self.text_directory, f"{trace}{SAY_SUFFIX}", say.model_dump_json()
            ):
                self._next[trace] = index

    def _persist(self, directory: Path | None, name: str, line: str) -> bool:
        """Append one line (caller holds the lock). A failure is counted, never raised."""
        if directory is None:
            return True
        try:
            self._append(directory / name, line + "\n")
            self._failures = 0
            return True
        except Exception:  # noqa: BLE001 - a live view must not take the run down with it
            self._failures += 1
            if self._failures >= MAX_FAILURES:
                self.disabled = True
                log.warning("live stage output switched off after repeated write failures")
            return False

    def _append(self, path: Path, line: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(line)


# --- reading -----------------------------------------------------------------------------------


def _complete_lines(path: Path) -> list[str]:
    """The finished lines of a file. A last line without its newline (a write in progress) is
    left out. A missing file reads as empty."""
    try:
        raw = path.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return []
    return raw.split("\n")[:-1]


def _read(directory: Path | str, trace_id: str, suffix: str, model: Any) -> list[Any]:
    if not _ID.match(trace_id or ""):
        return []
    found: dict[int, Any] = {}
    for line in _complete_lines(Path(directory) / f"{trace_id}{suffix}"):
        if not line.strip():
            continue
        try:
            record = model.model_validate_json(line)
        except ValueError:  # not JSON, or a field the type refuses: dropped, never passed on
            continue
        found.setdefault(record.i, record)
    return [found[i] for i in sorted(found)]


def read_live(directory: Path | str, trace_id: str) -> list[StageEvent]:
    """The events of one live run, in order. A trace id that is not a plain id reads nothing.

    Any line that is not a valid event is dropped: the reader never lets text through that the
    event type would refuse.
    """
    return _read(directory, trace_id, SUFFIX, StageEvent)


def read_say(directory: Path | str, trace_id: str) -> list[Say]:
    """The says of one run, in order (same safety rules as ``read_live``)."""
    return _read(directory, trace_id, SAY_SUFFIX, Say)


def read_run(
    live_directory: Path | str, text_directory: Path | str, trace_id: str
) -> tuple[list[StageEvent], list[Say]]:
    """Events and says of one run, cut at the first gap in their shared sequence.

    The says are read first and the events second, so anything written before an event is already
    visible. If a line is still missing, the run is shown only up to it: a say can never appear
    after steps that come later in the run, so what a viewer has seen stays true.
    """
    says = read_say(text_directory, trace_id)
    events = read_live(live_directory, trace_id)
    seen = {e.i for e in events} | {s.i for s in says}
    cut = 0
    while cut in seen:
        cut += 1
    return [e for e in events if e.i < cut], [s for s in says if s.i < cut]
