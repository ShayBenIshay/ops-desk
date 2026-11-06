"""Alert rules: trace events and thresholds in, alerts out. Pure, so nothing here sends anything.

An alert's text is built only from its kind, the agent, numbers and policy rule names. It never
carries a request name (that is the question in ``trace: args: full``), an ``error`` string, a tool
result or a client name, because alerts are meant to leave the machine (phase 4b: Telegram).

Each alert has a stable ``key`` so a sender can remember what it already sent.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, tzinfo
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from opsdesk.timeutil import local_day
from opsdesk.tracing.events import TraceEvent
from opsdesk.tracing.view import summarize


class AlertsConfig(BaseModel):
    """Thresholds. A threshold of ``None`` (or a switch of ``False``) turns that rule off."""

    model_config = ConfigDict(extra="forbid")

    max_request_cost_usd: Decimal | None = Decimal("0.25")  # one request, all its model calls
    max_daily_cost_usd: Decimal | None = Decimal("5.00")  # per UTC day, all requests
    max_request_latency_s: float | None = 120  # the top-level request only
    on_errors: bool = True  # a request or model call that ended in error or timeout
    on_denials: bool = True  # the gateway refused a tool call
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


# Only these spans ending badly mean the run itself failed. A tool that returns a readable error
# (an unknown client name, a refused write) is normal behaviour the model handles, not an alert.
_RUN_KINDS = {"request", "model_call"}
_BAD_OUTCOMES = {"error", "timeout"}


def evaluate(events: list[TraceEvent], config: AlertsConfig, tz: tzinfo = UTC) -> list[Alert]:
    """``tz`` decides where a day starts for the daily limit. Alert timestamps stay UTC."""
    by_trace: dict[str, list[TraceEvent]] = defaultdict(list)
    for e in events:
        by_trace[e.trace_id].append(e)

    alerts: list[Alert] = []
    for trace_id, group in by_trace.items():
        alerts += _trace_alerts(trace_id, group, config)
    if config.max_daily_cost_usd is not None:
        alerts += _daily_cost(events, config.max_daily_cost_usd, tz)
    return sorted(alerts, key=lambda a: (a.ts, a.key))


def _trace_alerts(trace_id: str, group: list[TraceEvent], config: AlertsConfig) -> list[Alert]:
    summary = summarize(group)
    root = min(group, key=lambda e: (e.parent_span_id is not None, e.seq))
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
                )
            )
    return out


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
