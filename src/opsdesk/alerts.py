"""Alert rules: trace events and thresholds in, alerts out. Pure, so nothing here sends anything.

An alert's ``message`` is built only from its kind, the agent, numbers and policy rule names. Its
optional ``detail`` (a snippet of the question and, for a filed proposal, the proposal's file and
reason) is built only when the caller passes an ``AlertContext`` (the transcripts and the proposal
store), which happens only for Telegram and the CLI while ``stage.text`` is on. Neither ever carries
a request name, an ``error`` string, tool arguments or a tool result. The dashboard passes no
context, so its alerts carry no record text.

Each alert has a stable ``key`` so a sender can remember what it already sent.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, tzinfo
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from opsdesk.timeutil import local_day
from opsdesk.tracing.events import TraceEvent
from opsdesk.tracing.stage_events import NAME
from opsdesk.tracing.stage_events import _id as safe_id
from opsdesk.tracing.stage_text import Say, shorten
from opsdesk.tracing.view import summarize


class AlertsConfig(BaseModel):
    """Thresholds. A threshold of ``None`` (or a switch of ``False``) turns that rule off."""

    model_config = ConfigDict(extra="forbid")

    max_request_cost_usd: Decimal | None = Decimal("0.25")  # one request, all its model calls
    max_daily_cost_usd: Decimal | None = Decimal("5.00")  # per UTC day, all requests
    max_request_latency_s: float | None = 120  # the top-level request only
    on_errors: bool = True  # a request or model call that ended in error or timeout
    on_denials: bool = True  # the gateway refused a tool call
    # A proposal was filed (only sent when the text channel is on: it names the proposal).
    on_proposals: bool = True
    # Delivery (phase 4b). The state file remembers which alerts were already sent; a relative
    # path is resolved against the config file's folder.
    state_file: Path = Path("alerts-sent.json")
    send_after_ask: bool = False  # `opsdesk ask` sends the new alerts of today when it finishes


@dataclass(frozen=True)
class Alert:
    key: str  # stable and unique per alert; the sender's dedup key
    kind: str  # request-cost | daily-cost | error | denial | latency
    ts: str  # when the thing happened (UTC); alerts are listed in this order
    agent: str
    trace_id: str | None
    message: str
    detail: str = ""  # extra lines (the question, a proposal); empty unless a context was given


# Only these spans ending badly mean the run itself failed. A tool that returns a readable error
# (an unknown client name, a refused write) is normal behaviour the model handles, not an alert.
_RUN_KINDS = {"request", "model_call"}
_BAD_OUTCOMES = {"error", "timeout"}


@dataclass(frozen=True)
class AlertContext:
    """What an alert's detail is built from: each trace's transcript and the proposals filed."""

    says: dict[str, list[Say]] = field(default_factory=dict)  # trace id -> says
    proposals: list[Any] = field(default_factory=list)  # opsdesk.proposals.Proposal records


QUESTION_CHARS = 100
RATIONALE_CHARS = 160
_NAME = re.compile(NAME)


def _epoch(stamp: str) -> float:
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        return 0.0
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp()


def _question(root: TraceEvent, context: AlertContext | None) -> str:
    """``Q: "..."`` from what the user asked in this run, or an empty string."""
    if context is None:
        return ""
    span = safe_id(root.span_id)
    for say in context.says.get(root.trace_id, []):
        if say.kind == "ask" and say.speaker == "you" and say.span == span and say.text.strip():
            return f'Q: "{shorten(say.text, QUESTION_CHARS)}"'
    return ""


def _match_proposal(span: TraceEvent, context: AlertContext, used: set[str]) -> Any | None:
    """The proposal record this tool call filed: same tool, created while the call ran."""
    start = _epoch(span.ts) - 1
    end = start + 1 + (span.latency_ms or 0) / 1000 + 2
    found = [
        p
        for p in context.proposals
        if p.tool == span.name and p.id not in used and start <= _epoch(p.created) <= end
    ]
    return min(found, key=lambda p: (p.created, p.id)) if found else None


def evaluate(
    events: list[TraceEvent],
    config: AlertsConfig,
    tz: tzinfo = UTC,
    context: AlertContext | None = None,
) -> list[Alert]:
    """``tz`` decides where a day starts for the daily limit. Alert timestamps stay UTC.

    ``context`` adds a ``detail`` to the alerts of a request and the proposal alerts; without it
    (the dashboard, or ``stage.text`` off) every alert is exactly what it was before.
    """
    by_trace: dict[str, list[TraceEvent]] = defaultdict(list)
    for e in events:
        by_trace[e.trace_id].append(e)

    alerts: list[Alert] = []
    for trace_id, group in by_trace.items():
        alerts += _trace_alerts(trace_id, group, config, context)
    if config.max_daily_cost_usd is not None:
        alerts += _daily_cost(events, config.max_daily_cost_usd, tz)
    return sorted(alerts, key=lambda a: (a.ts, a.key))


def _trace_alerts(
    trace_id: str,
    group: list[TraceEvent],
    config: AlertsConfig,
    context: AlertContext | None = None,
) -> list[Alert]:
    summary = summarize(group)
    root = min(group, key=lambda e: (e.parent_span_id is not None, e.seq))
    question = _question(root, context)
    out: list[Alert] = []

    limit = config.max_request_cost_usd
    if limit is not None and summary.cost_usd > limit:
        out.append(
            Alert(
                key=f"request-cost:{trace_id}",
                kind="request-cost",
                ts=root.ts,
                agent=root.agent,
                trace_id=trace_id,
                message=f"request cost ${summary.cost_usd:.2f}, limit ${limit:.2f}",
                detail=question,
            )
        )

    if config.on_errors:
        failed = sorted(
            (e for e in group if e.kind in _RUN_KINDS and e.outcome in _BAD_OUTCOMES),
            key=lambda e: e.seq,
        )
        if failed:
            first = failed[0]
            out.append(
                Alert(
                    key=f"error:{trace_id}",
                    kind="error",
                    ts=first.ts,
                    agent=first.agent,
                    trace_id=trace_id,
                    message=f"{first.kind} ended in {first.outcome} "
                    f"({len(failed)} failing span{'s' if len(failed) != 1 else ''})",
                    detail=question,
                )
            )

    if config.on_denials:
        denied = sorted(
            (e for e in group if e.kind == "policy_decision" and e.name == "deny"),
            key=lambda e: e.seq,
        )
        if denied:
            rules = sorted({str(e.meta["rule"]) for e in denied if e.meta.get("rule")})
            names = f" (rules: {', '.join(rules)})" if rules else ""
            out.append(
                Alert(
                    key=f"denial:{trace_id}",
                    kind="denial",
                    ts=denied[0].ts,
                    agent=denied[0].agent,
                    trace_id=trace_id,
                    message=f"{len(denied)} tool call{'s' if len(denied) != 1 else ''} "
                    f"denied by policy{names}",
                    detail=_denial_detail(question, group, context),
                )
            )

    seconds = config.max_request_latency_s
    if seconds is not None and root.parent_span_id is None and root.latency_ms is not None:
        if root.latency_ms / 1000 > seconds:
            out.append(
                Alert(
                    key=f"latency:{trace_id}",
                    kind="latency",
                    ts=root.ts,
                    agent=root.agent,
                    trace_id=trace_id,
                    message=f"request took {root.latency_ms / 1000:.0f}s, limit {seconds:.0f}s",
                    detail=question,
                )
            )

    if config.on_proposals and context is not None:
        used: set[str] = set()
        filed = sorted(
            (
                e
                for e in group
                if e.kind == "tool_call" and e.name.startswith("propose_") and e.outcome == "ok"
            ),
            key=lambda e: e.seq,
        )
        for e in filed:
            match = _match_proposal(e, context, used)
            if match is not None:
                used.add(match.id)
            tool = e.name if _NAME.match(e.name) else "unknown_tool"
            out.append(
                Alert(
                    key=f"proposal:{trace_id}:{e.span_id}",
                    kind="proposal",
                    ts=e.ts,
                    agent=e.agent,
                    trace_id=trace_id,
                    message=f"proposal filed via {tool}",
                    detail="\n".join(_proposal_lines(question, match)),
                )
            )
    return out


def _denial_detail(question: str, group: list[TraceEvent], context: AlertContext | None) -> str:
    if context is None:
        return ""
    tools = sorted(
        {
            e.name if _NAME.match(e.name) else "unknown_tool"
            for e in group
            if e.kind == "tool_call" and e.outcome == "denied"
        }
    )
    lines = [question] if question else []
    if tools:
        lines.append(f"tools: {', '.join(tools)}")
    return "\n".join(lines)


def _proposal_lines(question: str, match: Any | None) -> list[str]:
    lines = [question] if question else []
    if match is None:
        lines.append("review: opsdesk proposals list")
    else:
        lines.append(f"{match.id} {match.file}: {shorten(match.rationale, RATIONALE_CHARS)}")
        lines.append(f"review: opsdesk proposals show {match.id}")
    return lines


def _daily_cost(events: list[TraceEvent], limit: Decimal, tz: tzinfo) -> list[Alert]:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    last_ts: dict[str, str] = {}
    for e in events:
        if e.kind != "model_call" or e.cost_usd is None:
            continue
        day = local_day(e.ts, tz)
        totals[day] += e.cost_usd
        last_ts[day] = max(last_ts.get(day, ""), e.ts)
    return [
        Alert(
            key=f"daily-cost:{day}",
            kind="daily-cost",
            ts=last_ts[day],
            agent="-",
            trace_id=None,
            message=f"{day} total cost ${total:.2f}, limit ${limit:.2f}",
        )
        for day, total in totals.items()
        if total > limit
    ]
