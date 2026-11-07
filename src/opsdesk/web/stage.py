"""The replay stage: turn one trace into a scene script the browser plays.

The script is a list of timed steps (who does what, where). Only allow-listed words leave this
module: agent, tool and rule names that look like plain identifiers, fixed phrases and numbers.
Never the request name (the question, with ``args: full``), an error string, tool arguments or
results, or a client name. A name that is not a plain identifier (a model can invent a tool name)
is replaced by a fixed word. Timing is compressed on purpose: each step has a fixed short length,
not the real latency.
"""

from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal
from typing import Any

from opsdesk.tracing.events import TraceEvent
from opsdesk.tracing.view import resolve_trace_id, summarize

_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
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
}


def _name(raw: object, fallback: str) -> str:
    return raw if isinstance(raw, str) and _NAME.match(raw) else fallback


class _Script:
    def __init__(self) -> None:
        self.steps: list[dict[str, Any]] = []
        self.clock = 0.0
        self.at: dict[str, str] = {}  # where each actor stands (its own name = its home)
        self.total = Decimal(0)

    def add(self, do: str, actor: str, **fields: Any) -> None:
        dur = _DUR[do]
        self.steps.append(
            {"t": round(self.clock, 3), "dur": dur, "actor": actor, "do": do, **fields}
        )
        self.clock = round(self.clock + dur, 3)

    def go(self, actor: str, place: str) -> None:
        if self.at.get(actor, actor) != place:
            self.add("walk", actor, to=place)
            self.at[actor] = place


def build_scene(events: list[TraceEvent], prefix: str) -> dict[str, Any]:
    """One trace as a scene. ``prefix`` is any unique start of a trace id (LookupError if not)."""
    trace_id = resolve_trace_id(events, prefix)
    group = [e for e in events if e.trace_id == trace_id]
    ids = {e.span_id for e in group}
    children: dict[str | None, list[TraceEvent]] = defaultdict(list)
    for e in group:
        # A span whose parent is missing (a torn file) is played at the top level, not lost.
        children[e.parent_span_id if e.parent_span_id in ids else None].append(e)
    for siblings in children.values():
        siblings.sort(key=lambda e: (e.ts, e.seq))

    script = _Script()

    def visit_children(e: TraceEvent) -> None:
        for child in children.get(e.span_id, []):
            visit(child, top=False)

    def sad_if_failed(e: TraceEvent, actor: str) -> None:
        if e.outcome in _BAD:
            script.add("emote", actor, emote="sad")

    def visit(e: TraceEvent, top: bool) -> None:
        actor = _name(e.agent, "unknown")
        if e.kind == "request":
            if top:
                script.add("say", actor, text="New request")
            visit_children(e)
        elif e.kind == "model_call":
            script.go(actor, actor)
            script.add("think", actor)
            sad_if_failed(e, actor)
            if e.cost_usd is not None:
                script.total += e.cost_usd
                script.add("coins", actor, total_usd=f"{script.total:.4f}")
        elif e.kind == "tool_call":
            visit_tool(e, actor)
        elif e.kind == "policy_decision" and e.name == "deny":
            rule = _name(e.meta.get("rule"), "unknown_rule")
            script.add("guard", actor, rule=rule)

    def visit_tool(e: TraceEvent, actor: str) -> None:
        if e.name.startswith("ask_"):
            target = _name(e.name[4:], "unknown")
            script.go(actor, target)
            script.add("say", actor, text=f"Asking {target}")
            visit_children(e)
            sad_if_failed(e, actor)
            return
        script.go(actor, actor)
        script.add("work", actor, label=_name(e.name, "unknown_tool"))
        visit_children(e)
        sad_if_failed(e, actor)
        if e.name.startswith("propose_") and e.outcome == "ok":
            script.add("paper", actor, to="outbox")

    for top in children.get(None, []):
        visit(top, top=True)

    s = summarize(group)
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
    }
