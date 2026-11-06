"""Turn raw events into something a human can read: a per-request tree and a trace list."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from opsdesk.tracing.events import TraceEvent


@dataclass
class TraceSummary:
    trace_id: str
    ts: str
    seq: int  # tie-breaker for requests that start within the same millisecond
    agent: str
    name: str
    outcome: str | None
    latency_ms: float | None
    model_calls: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal


def summarize(events: list[TraceEvent]) -> TraceSummary:
    """One trace's totals. Cost and tokens come from model_call events only (no double counting)."""
    root = min(events, key=lambda e: (e.parent_span_id is not None, e.seq))
    calls = [e for e in events if e.kind == "model_call"]
    return TraceSummary(
        trace_id=root.trace_id,
        ts=root.ts,
        seq=root.seq,
        agent=root.agent,
        name=root.name,
        outcome=root.outcome,
        latency_ms=root.latency_ms,
        model_calls=len(calls),
        tool_calls=sum(1 for e in events if e.kind == "tool_call"),
        input_tokens=sum(
            (e.input_tokens or 0) + (e.cache_read_tokens or 0) + (e.cache_write_tokens or 0)
            for e in calls
        ),
        output_tokens=sum(e.output_tokens or 0 for e in calls),
        cost_usd=sum((e.cost_usd or Decimal(0) for e in calls), Decimal(0)),
    )


def list_traces(events: list[TraceEvent], limit: int = 20) -> list[TraceSummary]:
    by_trace: dict[str, list[TraceEvent]] = defaultdict(list)
    for e in events:
        by_trace[e.trace_id].append(e)
    summaries = [summarize(group) for group in by_trace.values()]
    return sorted(summaries, key=lambda s: (s.ts, s.seq), reverse=True)[:limit]


def resolve_trace_id(events: list[TraceEvent], prefix: str) -> str:
    """Accept a unique prefix of a trace id, like git does for commits."""
    ids = sorted({e.trace_id for e in events if e.trace_id.startswith(prefix)})
    if not ids:
        raise LookupError(f"no trace matches '{prefix}'")
    if len(ids) > 1:
        raise LookupError(f"'{prefix}' is ambiguous: {', '.join(ids)}")
    return ids[0]


def _ms(value: float | None) -> str:
    if value is None:
        return "-"
    return f"{value / 1000:.2f}s" if value >= 1000 else f"{value:.0f}ms"


def _cost(value: Decimal | None) -> str:
    return f"${value:.4f}" if value is not None else ""


def _line(e: TraceEvent) -> str:
    parts = [e.kind, e.name]
    if e.kind == "request" and e.parent_span_id:
        parts = [e.kind, f"({e.agent})", e.name]  # a delegated agent's run, nested in its caller's
    if e.outcome and e.outcome != "ok" or e.kind == "policy_decision":
        parts.append(f"[{e.outcome}]")
    parts.append(_ms(e.latency_ms) if e.kind != "policy_decision" else "")
    if e.kind == "model_call":
        cached = f" + {e.cache_read_tokens:,} cached" if e.cache_read_tokens else ""
        written = f" + {e.cache_write_tokens:,} written" if e.cache_write_tokens else ""
        parts.append(f"in {e.input_tokens or 0:,}{cached}{written} out {e.output_tokens or 0:,}")
        parts.append(_cost(e.cost_usd))
    if e.kind == "tool_call" and e.args:  # only present when the trace was recorded with args=full
        parts.append("args=" + json.dumps(e.args, default=str, ensure_ascii=False)[:200])
    if e.kind == "policy_decision" and e.meta.get("rule"):
        parts.append(f"rule={e.meta['rule']}")
    if e.error:
        parts.append(f"-- {e.error[:90]}")
    return " ".join(p for p in parts if p)


def render_tree(events: list[TraceEvent]) -> str:
    """ASCII tree of one trace (ASCII so it prints on any Windows console)."""
    children: dict[str | None, list[TraceEvent]] = defaultdict(list)
    ids = {e.span_id for e in events}
    for e in events:
        # An event whose parent is missing (torn file) is shown at the top level, not lost.
        children[e.parent_span_id if e.parent_span_id in ids else None].append(e)
    for group in children.values():
        group.sort(key=lambda e: (e.ts, e.seq))

    lines: list[str] = []

    def walk(parent: str | None, prefix: str) -> None:
        group = children.get(parent, [])
        for i, e in enumerate(group):
            last = i == len(group) - 1
            if parent is None:
                lines.append(_line(e))
                walk(e.span_id, "")
            else:
                lines.append(f"{prefix}{'`-- ' if last else '|-- '}{_line(e)}")
                walk(e.span_id, prefix + ("    " if last else "|   "))

    walk(None, "")
    s = summarize(events)
    lines.append("")
    lines.append(
        f"total: {s.model_calls} model calls, {s.tool_calls} tool calls, {_ms(s.latency_ms)}, "
        f"in {s.input_tokens:,} (incl. cached) out {s.output_tokens:,}, "
        f"{_cost(s.cost_usd) or 'cost unknown'}"
    )
    return "\n".join(lines)
