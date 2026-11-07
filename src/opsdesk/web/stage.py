"""The stage: turn stage events into a scene script the browser plays.

The script is a list of timed steps (who does what, where). Events (``tracing/stage_events.py``)
carry only allow-listed content, so this module only has to add fixed phrases and numbers. Never
the request name (the question, with ``args: full``), an error string, tool arguments or results,
or a client name reaches a step: the event type has no field for them.

Two timings share one reducer. ``compressed`` (replay): one global clock, each step a fixed short
length, not the real latency. ``realtime`` (live): a step starts when its event happened or when
its actor is free, whichever is later, and a thinking or working step stays open (``dur`` is null)
until the matching end event closes it.
"""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from opsdesk.tracing.events import TraceEvent
from opsdesk.tracing.stage_events import ID, StageEvent, events_from_trace
from opsdesk.tracing.stage_live import SUFFIX, read_live, read_run
from opsdesk.tracing.stage_text import Say, shorten, tool_phrase
from opsdesk.tracing.view import resolve_trace_id, summarize
from opsdesk.web.stage_stats import facts_from_events, recap_from_events

_ID = re.compile(ID)
_BAD = {"error", "timeout"}

# Seconds each kind of step takes on the stage (at 1x speed).
_DUR = {
    "say": 1.2,
    "walk": 1.0,
    "work": 1.2,
    "think": 0.8,
    "paper": 1.0,
    "guard": 1.5,
    "emote": 1.0,
    "coins": 0.5,
    "speak": 1.6,  # longer than a bubble phrase: the text has to be read
}

STALE_AFTER_S = 600  # a run with no end event and no news for this long is called stale
MAX_STEPS_PER_POLL = 500
MAX_LIVE_RUNS = 5


def _epoch(stamp: str) -> float | None:
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.timestamp()


class _Script:
    def __init__(self, realtime: bool = False) -> None:
        self.realtime = realtime
        self.steps: list[dict[str, Any]] = []
        self.clock = 0.0  # compressed: where the next step starts
        self.offset = 0.0  # realtime: seconds since the run began, set per event
        self.lane: dict[str, float] = {}  # realtime: when each actor is next free
        self.at: dict[str, str] = {}  # where each actor stands (its own name = its home)
        self.total = Decimal(0)
        self.event_t: dict[int, float] = {}  # event index -> the scene time it is felt at

    @property
    def frontier(self) -> float:
        """Where the scene stands now: the end of the steps so far (replay) or the event's time."""
        return self.offset if self.realtime else self.clock

    def add(self, do: str, actor: str, *, open_: bool = False, **fields: Any) -> int:
        dur = _DUR[do]
        if self.realtime:
            t = max(self.offset, self.lane.get(actor, 0.0))
            self.lane[actor] = round(t + dur, 3)
        else:
            t = self.clock
            self.clock = round(t + dur, 3)
        self.steps.append(
            {
                "n": len(self.steps),
                "t": round(t, 3),
                "dur": None if open_ and self.realtime else dur,
                "actor": actor,
                "do": do,
                **fields,
            }
        )
        return len(self.steps) - 1

    def close(self, index: int) -> None:
        """Realtime: an open step ends now; it lasts as long as it really took (at least a beat)."""
        step = self.steps[index]
        if step["dur"] is None:
            step["dur"] = round(max(_DUR[step["do"]], self.offset - step["t"]), 3)

    def go(self, actor: str, place: str) -> None:
        if self.at.get(actor, actor) != place:
            self.add("walk", actor, to=place)
            self.at[actor] = place


def steps_from_events(
    events: list[StageEvent], mode: str = "compressed", says: list[Say] | None = None
) -> list[dict[str, Any]]:
    """Events in, timed steps out (see ``_reduce``, which also says when each event is felt)."""
    return _reduce(events, mode, says).steps


def _reduce(events: list[StageEvent], mode: str, says: list[Say] | None) -> _Script:
    """Events in, timed steps out. The same function serves replay and the live view.

    A step, once it exists, only ever changes by an open step closing: the steps of a shorter
    event list are a prefix of the steps of a longer one. While several delegations are open at
    once the desk stays home and only speaks; it walks to a specialist only when that is the one
    delegation in flight.

    ``says`` is the text channel. ``None`` means it is off: the scene is text-free, and tool
    steps keep their plain names. A list (even an empty one) means it is on: tool steps get
    phrases, and each say becomes a ``speak`` step placed by its anchor: a run's question
    right where the run starts, its answer right where it ends.
    """
    if mode not in ("compressed", "realtime"):
        raise ValueError(f"unknown stage mode '{mode}'")
    script = _Script(realtime=mode == "realtime")
    open_delegations = 0
    open_steps: dict[str, int] = {}  # span id -> index of the step it keeps open
    t0 = _epoch(events[0].ts) if events else None
    asks = {s.span: s for s in reversed(says or []) if s.kind == "ask"}
    answers = {s.span: s for s in reversed(says or []) if s.kind == "answer"}

    def sad_if_failed(e: StageEvent) -> None:
        if e.outcome in _BAD:
            script.add("emote", e.agent, emote="sad")

    def speak(s: Say | None) -> None:
        if s is None or not s.text.strip():
            return
        actor = s.to if s.speaker == "you" else s.speaker
        bubble = shorten(s.text)
        script.add(
            "speak",
            actor,
            kind=s.kind,
            speaker=s.speaker,
            to=s.to,
            text=f"You: {bubble}" if s.speaker == "you" else bubble,
            log=s.text.strip(),
        )

    for e in events:
        actor = e.agent
        first_step = len(script.steps)
        if script.realtime:
            here = _epoch(e.ts)
            script.offset = max(0.0, here - t0) if here is not None and t0 is not None else 0.0
        if e.kind == "run_start":
            if e.span in asks:
                speak(asks[e.span])
            elif e.parent is None:
                script.add("say", actor, text="New request")
        elif e.kind == "run_end":
            speak(answers.get(e.span))
        elif e.kind == "turn_start":
            script.go(actor, actor)
            open_steps[e.span] = script.add("think", actor, open_=True)
        elif e.kind == "turn_end":
            if e.span in open_steps:
                script.close(open_steps.pop(e.span))
            sad_if_failed(e)
            if e.cost_usd is not None:
                script.total += Decimal(e.cost_usd)
                script.add("coins", actor, total_usd=f"{script.total:.4f}")
        elif e.kind == "tool_start":
            script.go(actor, actor)
            label = e.name or "unknown_tool"
            if says is not None:
                label = tool_phrase(label)
            open_steps[e.span] = script.add("work", actor, open_=True, label=label)
        elif e.kind == "tool_end":
            if e.span in open_steps:
                script.close(open_steps.pop(e.span))
            sad_if_failed(e)
        elif e.kind == "delegate_start":
            target = e.target or "unknown"
            if open_delegations == 0:
                script.go(actor, target)
            script.add("say", actor, text=f"Asking {target}")
            open_delegations += 1
        elif e.kind == "delegate_end":
            open_delegations = max(0, open_delegations - 1)
            sad_if_failed(e)
        elif e.kind == "needs_you":
            if e.reason == "proposal":
                script.add("paper", actor, to="outbox")
            elif e.reason == "denied":
                script.add("guard", actor, rule=e.rule or "unknown_rule")
        # An event is felt when the first step it made starts; one that made no step (a tool
        # finishing) is felt where the scene stands, which is right after the step it ended.
        felt = script.steps[first_step]["t"] if len(script.steps) > first_step else script.frontier
        script.event_t[e.i] = round(felt, 3)
    return script


def build_scene(
    events: list[TraceEvent], prefix: str, says: list[Say] | None = None
) -> dict[str, Any]:
    """One trace as a scene. ``prefix`` is any unique start of a trace id (LookupError if not).

    ``says`` is the run's transcript when the text channel is on (see ``steps_from_events``)."""
    trace_id = resolve_trace_id(events, prefix)
    group = [e for e in events if e.trace_id == trace_id]
    s = summarize(group)
    events_ = events_from_trace(group)
    script = _reduce(events_, "compressed", says)
    return {
        "trace_id": trace_id,
        "summary": {
            "outcome": s.outcome,
            "cost_usd": f"{s.cost_usd:.4f}",
            "latency_ms": s.latency_ms,
            "model_calls": s.model_calls,
            "tool_calls": s.tool_calls,
        },
        "steps": script.steps,
        **_numbers(events_, script),
    }


def _numbers(events: list[StageEvent], script: _Script) -> dict[str, Any]:
    """The inspector's facts (each with its scene time) and the recap card: numbers only."""
    facts = [{**f, "t": script.event_t.get(f["i"], 0.0)} for f in facts_from_events(events)]
    return {"facts": facts, "recap": recap_from_events(events)}


# --- live runs ---------------------------------------------------------------------------------


def _state(events: list[StageEvent], age_s: float) -> str:
    if any(e.kind == "run_end" and e.parent is None for e in events):
        return "finished"
    return "stale" if age_s > STALE_AFTER_S else "running"


def _live_files(directory: Path) -> list[tuple[float, str]]:
    """(modified time, trace id) of every live file, newest first. Only listed names are used."""
    found = []
    try:
        for path in directory.glob(f"*{SUFFIX}"):
            trace = path.name[: -len(SUFFIX)]
            try:
                found.append((path.stat().st_mtime, trace))
            except OSError:
                continue
    except OSError:
        return []
    return sorted(found, reverse=True)


def live_runs(directory: Path | str, now: float | None = None) -> list[dict[str, Any]]:
    """The newest live runs: id, state, how many events, seconds since the last news."""
    now = time.time() if now is None else now
    runs = []
    for mtime, trace in _live_files(Path(directory)):
        events = read_live(directory, trace)
        if not events:
            continue
        age = max(0.0, now - mtime)
        runs.append(
            {
                "trace": events[0].trace,
                "state": _state(events, age),
                "events": len(events),
                "age_s": round(age, 1),
            }
        )
        if len(runs) >= MAX_LIVE_RUNS:
            break
    return runs


def resolve_live_id(directory: Path | str, prefix: str) -> str:
    """A unique prefix of a live run's trace id. The argument is only compared with names that
    were listed from the folder; it is never joined into a path."""
    if not _ID.match(prefix or ""):
        raise LookupError("no live run matches that id")
    ids = sorted(trace for _, trace in _live_files(Path(directory)) if trace.startswith(prefix))
    if not ids:
        raise LookupError("no live run matches that id")
    if len(ids) > 1:
        raise LookupError("that id matches more than one live run")
    return ids[0]


def live_update(
    directory: Path | str,
    prefix: str,
    after: int = 0,
    now: float | None = None,
    text_directory: Path | str | None = None,
) -> dict[str, Any]:
    """Steps of one live run from index ``after`` on, and where the next poll should start.

    ``text_directory`` is given only when the text channel is on; the scene then carries speak
    steps (record text). Without it the scene is text-free.

    ``next`` is the first step that may still change (an open one), or the end of what was sent, so
    a client that passes it back never misses a step that closed in the meantime.
    """
    now = time.time() if now is None else now
    trace = resolve_live_id(directory, prefix)
    if text_directory is None:
        events, says = read_live(directory, trace), None
    else:  # the text channel is on: events and says, cut at the first gap
        events, says = read_run(directory, text_directory, trace)
    script = _reduce(events, "realtime", says)
    steps = script.steps
    after = max(0, min(after, len(steps)))
    window = steps[after : after + MAX_STEPS_PER_POLL]
    open_ns = [s["n"] for s in steps if s["dur"] is None and s["n"] >= after]
    mtimes = dict((t, m) for m, t in _live_files(Path(directory)))
    age = max(0.0, now - mtimes.get(trace, now))
    state = _state(events, age)
    t0 = _epoch(events[0].ts) if events else None
    last = _epoch(events[-1].ts) if events else None
    if t0 is None or last is None:
        elapsed = 0.0
    elif state == "running":
        elapsed = max(last, now) - t0
    else:
        elapsed = last - t0
    return {
        "trace": trace,
        "state": state,
        "events": len(events),
        "elapsed_s": round(max(0.0, elapsed), 3),
        "next": min([*open_ns, after + len(window)]),
        "steps": window,
        **_numbers(events, script),
    }
