"""Numbers for the stage's inspector and recap card: facts, recap and roster.

Pure: stage events (or the config) in, plain dicts out. Everything returned is a fixed word, an
identifier that passed the same sanitizer the events use, an integer or a cost string, so none of it
can carry recorded text. Money is summed here with ``Decimal`` and sent as strings; the browser only
picks one to show and never adds costs up.

``facts`` are one row per thing an agent did (the inspector counts them up to the playback time);
``recap`` is the whole run in one dict (the card at the end); ``roster`` is what each agent is
configured to be (model, limits, risk tier, tools).
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, get_args

from opsdesk.app import AGENT_NAME
from opsdesk.config import Config, Effort
from opsdesk.policy import RISK_ORDER, Policy
from opsdesk.tracing.stage_events import NAME, StageEvent

_NAME = re.compile(NAME)
_MODEL = re.compile(r"^[a-z][a-z0-9._-]{0,47}$")  # model ids carry dots; no other field does
_ZERO = Decimal(0)
_FALLBACK_NAME = "unknown"


def money(value: Decimal) -> str:
    """4 decimals, the same format the dashboard header uses for a request's cost."""
    return f"{value:.4f}"


# --- facts -------------------------------------------------------------------------------------


def facts_from_events(events: list[StageEvent]) -> list[dict[str, Any]]:
    """What each agent did, in event order, with running cost totals.

    A fact: ``n`` (position), ``i`` (the event it comes from, so the scene builder can give it the
    time of the matching step), ``agent``, ``kind`` and the identifiers that belong to the kind, and
    ``own_cost`` / ``run_cost``: that agent's and the whole request's cost after this fact. A tool
    counts when it has finished; a delegation counts for both sides when it starts.
    """
    facts: list[dict[str, Any]] = []
    own: Counter[str] = Counter()
    run = _ZERO
    for event in events:
        rows = _rows(event)
        if event.kind == "turn_end" and event.cost_usd is not None:
            cost = Decimal(event.cost_usd)
            own[event.agent] += cost
            run += cost
        for row in rows:
            facts.append(
                {
                    "n": len(facts),
                    "i": event.i,
                    **row,
                    "own_cost": money(own[row["agent"]] or _ZERO),
                    "run_cost": money(run),
                }
            )
    return facts


def _rows(event: StageEvent) -> list[dict[str, Any]]:
    agent = event.agent
    if event.kind == "turn_end":
        return [{"agent": agent, "kind": "model_call", "name": event.name or "unknown_model"}]
    if event.kind == "tool_end" and event.name:
        return [{"agent": agent, "kind": "tool_call", "name": event.name}]
    if event.kind == "delegate_start" and event.target:
        return [
            {"agent": agent, "kind": "asked", "target": event.target},
            {"agent": event.target, "kind": "was_asked", "target": agent},
        ]
    if event.kind == "needs_you" and event.reason == "denied":
        return [{"agent": agent, "kind": "denied", "rule": event.rule or "unknown_rule"}]
    if event.kind == "needs_you" and event.reason == "proposal":
        return [{"agent": agent, "kind": "proposal", "name": event.name or "unknown_tool"}]
    return []


# --- recap -------------------------------------------------------------------------------------


def recap_from_events(events: list[StageEvent]) -> dict[str, Any]:
    """The whole run in numbers. ``finished`` is false until the top run has ended ("so far")."""
    root = _root_start(events)
    end = next((e for e in events if root and e.kind == "run_end" and e.span == root.span), None)

    cost = _ZERO
    by_agent: dict[str, Decimal] = {}
    delegations: Counter[tuple[str, str]] = Counter()
    rules: set[str] = set()
    model_calls = tool_calls = denied = proposals = 0
    for e in events:
        if e.kind == "turn_end":
            model_calls += 1
            spent = Decimal(e.cost_usd) if e.cost_usd is not None else _ZERO
            cost += spent
            by_agent[e.agent] = by_agent.get(e.agent, _ZERO) + spent
        elif e.kind == "tool_end":
            tool_calls += 1
        elif e.kind == "delegate_start" and e.target:
            delegations[(e.agent, e.target)] += 1
        elif e.kind == "needs_you" and e.reason == "denied":
            denied += 1
            rules.add(e.rule or "unknown_rule")
        elif e.kind == "needs_you" and e.reason == "proposal":
            proposals += 1

    return {
        "outcome": end.outcome if end else None,
        "finished": end is not None,
        "duration_s": _seconds(root.ts, end.ts) if root and end else None,
        "model_calls": model_calls,
        "tool_calls": tool_calls,
        "delegations": [{"from": a, "to": b, "count": n} for (a, b), n in delegations.items()],
        "cost_usd": money(cost),
        "cost_by_agent": {agent: money(spent) for agent, spent in by_agent.items()},
        "denied": {"count": denied, "rules": sorted(rules)},
        "proposals": proposals,
    }


def _root_start(events: list[StageEvent]) -> StageEvent | None:
    starts = [e for e in events if e.kind == "run_start"]
    return next((e for e in starts if e.parent is None), starts[0] if starts else None)


def _seconds(start: str, end: str) -> str | None:
    """Real seconds between two timestamps, one decimal; None if they do not parse."""
    try:
        delta = datetime.fromisoformat(end) - datetime.fromisoformat(start)
    except ValueError:
        return None
    if delta.total_seconds() < 0:
        return None
    return f"{Decimal(delta // timedelta(microseconds=1)) / 1_000_000:.1f}"


# --- roster ------------------------------------------------------------------------------------


def roster_from_config(config: Config, policy: Policy | None = None) -> list[dict[str, Any]]:
    """Per configured agent: model, effort, limits, risk tier and tool names (current config).

    Reads the config objects it is given and opens nothing. A value that is not a plain identifier
    (or a model id) becomes a fixed word. With no policy (the dashboard does not build the tool
    registry that resolving the default needs) every agent shows as read tier with no tools listed.
    """
    policy = policy or Policy.model_construct(agents={}, rules={})
    settings = config.agents if config.agents is not None else {AGENT_NAME: config.agent}
    default_risk = _FALLBACK_NAME if policy.agents else "read"
    out: list[dict[str, Any]] = []
    for name, s in settings.items():
        allowed = policy.agents.get(name)
        out.append(
            {
                "agent": _word(name),
                "model": s.model if _MODEL.match(str(s.model)) else _FALLBACK_NAME,
                "effort": _one_of(s.effort, get_args(Effort)),
                "max_turns": s.max_turns if isinstance(s.max_turns, int) else None,
                "max_cost_usd": money(s.max_cost_usd) if s.max_cost_usd is not None else None,
                "max_risk": _one_of(allowed.max_risk, RISK_ORDER) if allowed else default_risk,
                "tools": [_word(t, "unknown_tool") for t in allowed.tools] if allowed else [],
            }
        )
    return out


def _word(raw: object, fallback: str = _FALLBACK_NAME) -> str:
    return raw if isinstance(raw, str) and _NAME.match(raw) else fallback


def _one_of(raw: object, choices: tuple[Any, ...]) -> str:
    return raw if isinstance(raw, str) and raw in choices else _FALLBACK_NAME
