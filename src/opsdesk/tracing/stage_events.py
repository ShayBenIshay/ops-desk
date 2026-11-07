"""StageEvent: the one event format the stage (replay and live) is built from.

An event holds no free text at all: every field is a ``Literal``, a pattern-checked identifier or
id, an int, a timestamp or a number string. So an event can be written to disk and read by another
process without any recorded text (a question, an error, a tool argument, a client name) coming
along. ``StageEvent.make`` is the only way events are built; it replaces a value that does not fit
with a fixed word (or a hash, for an id) instead of passing it through.

Pure: no Flask, no I/O. ``events_from_trace`` turns stored spans into events (replay); the live
emitter (``tracing/stage_live.py``) builds the same events while a run happens.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from opsdesk.tracing.events import TraceEvent

KINDS = Literal[
    "run_start",
    "run_end",
    "turn_start",
    "turn_end",
    "tool_start",
    "tool_end",
    "delegate_start",
    "delegate_end",
    "needs_you",
]
Reason = Literal["proposal", "denied"]
EventOutcome = Literal["ok", "error", "denied", "timeout"]

NAME = r"^[a-z][a-z0-9_-]{0,31}$"
MODEL = r"^[a-z][a-z0-9._-]{0,47}$"  # a model id may carry dots; no other name does
ID = r"^[A-Za-z0-9_-]{1,40}$"
STAMP = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?(Z|[+-]\d{2}:\d{2})?$"
COST = r"^\d{1,6}\.\d{8}$"

_NAME = re.compile(NAME)
_MODEL = re.compile(MODEL)
_ID = re.compile(ID)
_STAMP = re.compile(STAMP)
_OUTCOMES = {"ok", "error", "denied", "timeout"}
_EPOCH = "1970-01-01T00:00:00.000Z"

# The only fields each kind may carry. Anything else passed to ``make`` is dropped.
_FIELDS: dict[str, set[str]] = {
    "run_start": set(),
    "run_end": {"outcome"},
    "turn_start": {"name"},  # the model id
    "turn_end": {"name", "outcome", "cost_usd"},
    "tool_start": {"name"},
    "tool_end": {"name", "outcome"},
    "delegate_start": {"target"},
    "delegate_end": {"target", "outcome"},
    "needs_you": {"reason", "name", "rule"},
}
# What a name that is not a plain identifier becomes, per field.
_FALLBACK = {
    "agent": "unknown",
    "name": "unknown_tool",
    "target": "unknown",
    "rule": "unknown_rule",
}


class StageEvent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    v: Literal[1] = 1
    i: int = Field(ge=0)  # order within one run
    trace: str = Field(pattern=ID)
    span: str = Field(pattern=ID)
    parent: str | None = Field(default=None, pattern=ID)
    ts: str = Field(pattern=STAMP)  # start time for *_start, end time for *_end
    kind: KINDS
    agent: str = Field(pattern=NAME)
    name: str | None = Field(default=None, pattern=MODEL)  # tool name, or model id on turns
    target: str | None = Field(default=None, pattern=NAME)  # specialist asked
    rule: str | None = Field(default=None, pattern=NAME)  # policy rule that refused
    reason: Reason | None = None
    outcome: EventOutcome | None = None
    cost_usd: str | None = Field(default=None, pattern=COST)

    @classmethod
    def make(cls, i: int, kind: str, **raw: Any) -> StageEvent:
        """Build an event from raw recorded values; only allow-listed content survives."""
        if kind not in _FIELDS:
            raise ValueError(f"unknown stage event kind '{kind}'")
        fields: dict[str, Any] = {
            "i": i,
            "kind": kind,
            "trace": _id(raw.get("trace")),
            "span": _id(raw.get("span")),
            "parent": _id(raw["parent"]) if raw.get("parent") is not None else None,
            "ts": _stamp(raw.get("ts")),
            "agent": _name(raw.get("agent"), "agent"),
        }
        for key in _FIELDS[kind]:
            value = raw.get(key)
            if value is None:
                continue
            if key == "name" and kind.startswith("turn_"):
                fields[key] = (
                    value if isinstance(value, str) and _MODEL.match(value) else "unknown_model"
                )
            elif key in ("name", "target", "rule"):
                fields[key] = _name(value, key)
            elif key == "outcome":
                if value in _OUTCOMES:
                    fields[key] = value
            elif key == "reason":
                if value in ("proposal", "denied"):
                    fields[key] = value
            elif key == "cost_usd":
                cost = _cost(value)
                if cost is not None:
                    fields[key] = cost
        return cls(**fields)


def _name(raw: object, field: str) -> str:
    return raw if isinstance(raw, str) and _NAME.match(raw) else _FALLBACK[field]


def _id(raw: object) -> str:
    """Ids are generated, never typed, but one that does not fit is hidden behind a stable hash."""
    if isinstance(raw, str) and _ID.match(raw):
        return raw
    return "x_" + hashlib.sha256(str(raw).encode("utf-8", "replace")).hexdigest()[:10]


def _stamp(raw: object) -> str:
    return raw if isinstance(raw, str) and _STAMP.match(raw) else _EPOCH


def _cost(raw: object) -> str | None:
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        return None
    if not value.is_finite() or value < 0 or value >= 1_000_000:
        return None
    return format(value.quantize(Decimal("0.00000001")), "f")


def end_stamp(start: str, latency_ms: float | None) -> str:
    """The end time of a span: its start plus its latency (the start itself if either is bad)."""
    try:
        moment = datetime.fromisoformat(start)
        ended = moment + timedelta(milliseconds=latency_ms or 0)
    except (ValueError, OverflowError):
        return start
    text = ended.isoformat(timespec="milliseconds")
    return text if _STAMP.match(text) else start


def start_spec(kind: str, name: str) -> tuple[str, dict[str, Any]] | None:
    """The event a span of this trace kind produces when it STARTS (None: it has none)."""
    if kind == "request":
        return "run_start", {}
    if kind == "model_call":
        return "turn_start", {"name": name}
    if kind == "tool_call":
        if name.startswith("ask_"):
            return "delegate_start", {"target": name[4:]}
        return "tool_start", {"name": name}
    return None


def end_specs(e: TraceEvent) -> list[tuple[str, dict[str, Any]]]:
    """The events a finished span produces, in order. Shared by replay and the live emitter."""
    if e.kind == "request":
        return [("run_end", {"outcome": e.outcome})]
    if e.kind == "model_call":
        return [("turn_end", {"name": e.name, "outcome": e.outcome, "cost_usd": e.cost_usd})]
    if e.kind == "tool_call" and e.name.startswith("ask_"):
        return [("delegate_end", {"target": e.name[4:], "outcome": e.outcome})]
    if e.kind == "tool_call":
        specs: list[tuple[str, dict[str, Any]]] = [
            ("tool_end", {"name": e.name, "outcome": e.outcome})
        ]
        if e.name.startswith("propose_") and e.outcome == "ok":
            specs.append(("needs_you", {"reason": "proposal", "name": e.name}))
        return specs
    if e.kind == "policy_decision" and e.name == "deny":
        return [("needs_you", {"reason": "denied", "rule": e.meta.get("rule")})]
    return []


def events_from_trace(trace: list[TraceEvent]) -> list[StageEvent]:
    """One trace's spans as stage events, in the order the replay plays them.

    Depth first, siblings by start time, so parallel ``ask_*`` calls stay one after another here
    (the live view gets the real, interleaved order). A span whose parent is missing (a torn file)
    is played at the top level, not lost.
    """
    ids = {e.span_id for e in trace}
    children: dict[str | None, list[TraceEvent]] = defaultdict(list)
    for e in trace:
        children[e.parent_span_id if e.parent_span_id in ids else None].append(e)
    for siblings in children.values():
        siblings.sort(key=lambda e: (e.ts, e.seq))

    out: list[StageEvent] = []

    def emit(kind: str, e: TraceEvent, extra: dict[str, Any], *, end: bool) -> None:
        out.append(
            StageEvent.make(
                len(out),
                kind,
                trace=e.trace_id,
                span=e.span_id,
                parent=e.parent_span_id if e.parent_span_id in ids else None,
                ts=end_stamp(e.ts, e.latency_ms) if end else e.ts,
                agent=e.agent,
                **extra,
            )
        )

    def visit(e: TraceEvent) -> None:
        if (start := start_spec(e.kind, e.name)) is not None:
            emit(start[0], e, start[1], end=False)
        for child in children.get(e.span_id, []):
            visit(child)
        for kind, extra in end_specs(e):
            emit(kind, e, extra, end=True)

    for top in children.get(None, []):
        visit(top)
    return out
