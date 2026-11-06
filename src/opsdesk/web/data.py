"""What the dashboard shows, as plain dicts (the pages and the JSON API both use these).

Money is a string with four decimals, never a float. Nothing here writes anything.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, timedelta, tzinfo
from decimal import Decimal
from typing import Any

from opsdesk.proposals import Proposal
from opsdesk.timeutil import local_day
from opsdesk.tracing.events import TraceEvent
from opsdesk.tracing.view import resolve_trace_id, summarize

_RUN_KINDS = {"request", "model_call"}
_BAD_OUTCOMES = {"error", "timeout"}


def _money(value: Decimal) -> str:
    return f"{value:.4f}"


def _row(group: list[TraceEvent]) -> dict[str, Any]:
    s = summarize(group)
    return {
        "trace_id": s.trace_id,
        "ts": s.ts,
        "name": s.name,
        "agent": s.agent,
        "outcome": s.outcome,
        "latency_ms": s.latency_ms,
        "model_calls": s.model_calls,
        "tool_calls": s.tool_calls,
        "input_tokens": s.input_tokens,
        "output_tokens": s.output_tokens,
        "cost_usd": _money(s.cost_usd),
        "denials": sum(1 for e in group if e.kind == "policy_decision" and e.name == "deny"),
        "errors": sum(1 for e in group if e.kind in _RUN_KINDS and e.outcome in _BAD_OUTCOMES),
    }


def _by_trace(events: list[TraceEvent]) -> dict[str, list[TraceEvent]]:
    groups: dict[str, list[TraceEvent]] = defaultdict(list)
    for e in events:
        groups[e.trace_id].append(e)
    return groups


def trace_rows(events: list[TraceEvent], limit: int = 50) -> list[dict[str, Any]]:
    """The most recent traces first, one row each."""
    rows = [(summarize(g), _row(g)) for g in _by_trace(events).values()]
    rows.sort(key=lambda pair: (pair[0].ts, pair[0].seq), reverse=True)
    return [row for _, row in rows[:limit]]


def trace_detail(events: list[TraceEvent], prefix: str) -> dict[str, Any]:
    """One trace: a summary and its spans in tree order (each with its ``depth``).

    ``prefix`` may be any unique start of a trace id. Raises LookupError if it matches none or
    several (the message lists ids only).
    """
    trace_id = resolve_trace_id(events, prefix)
    group = [e for e in events if e.trace_id == trace_id]

    ids = {e.span_id for e in group}
    children: dict[str | None, list[TraceEvent]] = defaultdict(list)
    for e in group:
        # A span whose parent is missing (a torn file) is shown at the top level, not lost.
        children[e.parent_span_id if e.parent_span_id in ids else None].append(e)
    for siblings in children.values():
        siblings.sort(key=lambda e: (e.ts, e.seq))

    spans: list[dict[str, Any]] = []

    def walk(parent: str | None, depth: int) -> None:
        for e in children.get(parent, []):
            span = e.model_dump(mode="json")
            span["depth"] = depth
            spans.append(span)
            walk(e.span_id, depth + 1)

    walk(None, 0)
    return {"summary": _row(group), "spans": spans}


# --- overview ----------------------------------------------------------------------------------


def _tokens_in(e: TraceEvent) -> int:
    return (e.input_tokens or 0) + (e.cache_read_tokens or 0) + (e.cache_write_tokens or 0)


def _zero_day() -> dict[str, Any]:
    return {"requests": 0, "errors": 0, "denials": 0, "cost": Decimal(0), "in": 0, "out": 0}


def _usage() -> dict[str, Any]:
    return {"model_calls": 0, "cost": Decimal(0), "in": 0, "out": 0}


def _usage_rows(by: dict[str, dict[str, Any]], label: str) -> list[dict[str, Any]]:
    rows = [
        {
            label: name,
            "model_calls": u["model_calls"],
            "cost_usd": _money(u["cost"]),
            "input_tokens": u["in"],
            "output_tokens": u["out"],
        }
        for name, u in by.items()
    ]
    return sorted(rows, key=lambda r: (-Decimal(r["cost_usd"]), r[label]))


def overview(
    events: list[TraceEvent], today: date, days: int = 7, tz: tzinfo = UTC
) -> dict[str, Any]:
    """Totals per day (days start at midnight in ``tz``) for the last ``days`` days ending
    ``today``, plus cost by agent and model.

    Cost and tokens are counted from model calls (on the day each call started). ``requests`` are
    top-level requests (a specialist's nested request is part of its desk request). ``errors``
    counts requests in which a request or model call failed, on the day the request started; a
    tool that returns a readable error is not one. ``denials`` counts refused tool calls.
    """
    keys = [(today - timedelta(days=n)).isoformat() for n in range(days - 1, -1, -1)]
    per_day = {k: _zero_day() for k in keys}
    agents: dict[str, dict[str, Any]] = defaultdict(_usage)
    models: dict[str, dict[str, Any]] = defaultdict(_usage)
    latencies: list[float] = []

    for e in events:
        day = per_day.get(local_day(e.ts, tz))
        if day is None:
            continue
        if e.kind == "request" and e.parent_span_id is None:
            day["requests"] += 1
            if e.latency_ms is not None:
                latencies.append(e.latency_ms)
        elif e.kind == "policy_decision" and e.name == "deny":
            day["denials"] += 1
        elif e.kind == "model_call":
            cost = e.cost_usd or Decimal(0)
            day["cost"] += cost
            day["in"] += _tokens_in(e)
            day["out"] += e.output_tokens or 0
            for usage in (agents[e.agent], models[e.name]):
                usage["model_calls"] += 1
                usage["cost"] += cost
                usage["in"] += _tokens_in(e)
                usage["out"] += e.output_tokens or 0

    for group in _by_trace(events).values():
        root = min(group, key=lambda e: (e.parent_span_id is not None, e.seq))
        failed = any(e.kind in _RUN_KINDS and e.outcome in _BAD_OUTCOMES for e in group)
        root_day = local_day(root.ts, tz)
        if failed and root_day in per_day:
            per_day[root_day]["errors"] += 1

    busiest = max((d["cost"] for d in per_day.values()), default=Decimal(0))
    rows = [
        {
            "day": k,
            "requests": d["requests"],
            "errors": d["errors"],
            "denials": d["denials"],
            "cost_usd": _money(d["cost"]),
            "cost_pct": int(round(d["cost"] / busiest * 100)) if busiest else 0,
            "input_tokens": d["in"],
            "output_tokens": d["out"],
        }
        for k, d in per_day.items()
    ]
    totals = {
        "requests": sum(d["requests"] for d in per_day.values()),
        "errors": sum(d["errors"] for d in per_day.values()),
        "denials": sum(d["denials"] for d in per_day.values()),
        "cost_usd": _money(sum((d["cost"] for d in per_day.values()), Decimal(0))),
        "input_tokens": sum(d["in"] for d in per_day.values()),
        "output_tokens": sum(d["out"] for d in per_day.values()),
    }
    return {
        "today": today.isoformat(),
        "days": rows,
        "totals": totals,
        "by_agent": _usage_rows(agents, "agent"),
        "by_model": _usage_rows(models, "model"),
        "avg_latency_ms": sum(latencies) / len(latencies) if latencies else None,
        "slowest_ms": max(latencies) if latencies else None,
    }


# --- proposals ---------------------------------------------------------------------------------


def proposal_rows(proposals: list[Proposal], statuses: dict[str, str]) -> list[dict[str, Any]]:
    """Metadata only. The rationale and the diff hold record text, so they never leave the CLI;
    the size of the change (lines added and removed) is counted from the diff and is all we keep."""
    rows = []
    for p in proposals:
        lines = p.diff.splitlines()
        rows.append(
            {
                "id": p.id,
                "created": p.created,
                "tool": p.tool,
                "file": p.file,
                "status": statuses.get(p.id, "unknown"),
                "added": sum(1 for x in lines if x.startswith("+") and not x.startswith("+++")),
                "removed": sum(1 for x in lines if x.startswith("-") and not x.startswith("---")),
            }
        )
    return sorted(rows, key=lambda r: (r["created"], r["id"]), reverse=True)
