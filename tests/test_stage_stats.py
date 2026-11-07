"""Stage facts, recap and roster (inspector and recap design, step A).

What these tests guard: every number the inspector and the recap card show is made on the server
from stage events (identifiers and numbers only, never recorded text), money is summed with Decimal
and agrees across facts, recap and the dashboard header, and the roster passes through only
identifiers and numbers from the config.
"""

import json
import re
from decimal import Decimal

import pytest
from pydantic import ValidationError

from opsdesk.config import AgentSettings, Config
from opsdesk.policy import AgentPolicy, Policy
from opsdesk.tracing.stage_events import StageEvent, events_from_trace
from opsdesk.tracing.view import summarize
from opsdesk.web.stage_stats import facts_from_events, recap_from_events, roster_from_config
from test_alerts import SECRET, denial, ev, model_call, request
from test_stage import delegated_trace, tool_call

IDENT = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
MONEY = re.compile(r"^\d{1,6}\.\d{4}$")
FACT_WORDS = {"model_call", "tool_call", "asked", "was_asked", "denied", "proposal"}


def stage(trace):
    return events_from_trace(trace)


def money(trace) -> str:
    return f"{summarize(trace).cost_usd:.4f}"


def denied_trace():
    """desk -> model -> a refused tool call (rule no-agent-receipts) -> model."""
    return [
        request(latency_ms=4000.0),
        model_call(n=2, agent="desk", cost="0.10"),
        tool_call(n=3, name="propose_payment_correction", agent="desk", outcome="denied"),
        denial(n=4, parent="t1-t3", agent="desk"),
        model_call(n=5, agent="desk", cost="0.02"),
    ]


def parallel_trace():
    """desk asks finance and planner in the same turn."""
    return [
        request(latency_ms=9000.0),
        model_call(n=2, agent="desk", cost="0.01"),
        tool_call(n=3, name="ask_finance", agent="desk"),
        tool_call(n=4, name="ask_planner", agent="desk"),
        ev(span="t1-f", seq=5, kind="request", agent="finance", parent_span_id="t1-t3"),
        ev(
            span="t1-fm",
            seq=6,
            kind="model_call",
            agent="finance",
            name="claude-sonnet-5-5",
            parent_span_id="t1-f",
            cost_usd=Decimal("0.05"),
        ),
        ev(span="t1-p", seq=7, kind="request", agent="planner", parent_span_id="t1-t4"),
        ev(
            span="t1-pm",
            seq=8,
            kind="model_call",
            agent="planner",
            name="claude-sonnet-5-5",
            parent_span_id="t1-p",
            cost_usd=Decimal("0.03"),
        ),
    ]


def single_agent_trace():
    return [
        request(agent="main"),
        model_call(n=2, agent="main", cost="0.04"),
        tool_call(n=3, agent="main"),
        model_call(n=4, agent="main", cost="0.01"),
    ]


def proposal_trace():
    return [
        request(),
        model_call(n=2, agent="desk"),
        tool_call(n=3, name="propose_task_update", agent="desk"),
    ]


def ten_small_calls(cost):
    return [
        request(),
        *[model_call(n=n, agent="desk", cost=cost) for n in range(2, 12)],
    ]


ALL_TRACES = {
    "delegated": delegated_trace,
    "denied": denied_trace,
    "parallel": parallel_trace,
    "single": single_agent_trace,
    "proposal": proposal_trace,
}


# --- facts: what each one is -------------------------------------------------------------------


def by_kind(facts, kind):
    return [f for f in facts if f["kind"] == kind]


def test_a_model_call_is_a_fact_for_its_agent():
    facts = facts_from_events(stage([request(), model_call(n=2, agent="desk", cost="0.10")]))
    (f,) = by_kind(facts, "model_call")
    assert f["agent"] == "desk" and f["own_cost"] == "0.1000" and f["run_cost"] == "0.1000"


def test_a_finished_tool_is_a_fact_with_its_name():
    facts = facts_from_events(stage([request(), tool_call(n=3, agent="desk")]))
    (f,) = by_kind(facts, "tool_call")
    assert f["agent"] == "desk" and f["name"] == "list_payments"


def test_a_delegation_makes_asked_for_the_caller_and_was_asked_for_the_specialist():
    facts = facts_from_events(stage(delegated_trace()))
    (asked,) = by_kind(facts, "asked")
    (was,) = by_kind(facts, "was_asked")
    assert (asked["agent"], asked["target"]) == ("desk", "finance")
    assert (was["agent"], was["target"]) == ("finance", "desk")


def test_a_denial_is_a_fact_with_the_rule_for_the_agent_that_was_refused():
    (f,) = by_kind(facts_from_events(stage(denied_trace())), "denied")
    assert f["agent"] == "desk" and f["rule"] == "no-agent-receipts"


def test_a_filed_proposal_is_a_fact_with_the_tool():
    (f,) = by_kind(facts_from_events(stage(proposal_trace())), "proposal")
    assert f["agent"] == "desk" and f["name"] == "propose_task_update"


def test_facts_are_numbered_in_order_and_point_at_their_event():
    events = stage(delegated_trace())
    facts = facts_from_events(events)
    assert [f["n"] for f in facts] == list(range(len(facts)))
    assert [f["i"] for f in facts] == sorted(f["i"] for f in facts)
    for f in facts:
        assert 0 <= f["i"] < len(events)


def test_a_start_without_an_end_is_not_a_fact_yet():
    """Live: a tool that has started but not finished has not been 'run' yet."""
    events = [e for e in stage([request(), tool_call(n=3, agent="desk")]) if e.kind != "tool_end"]
    assert by_kind(facts_from_events(events), "tool_call") == []


# --- money -------------------------------------------------------------------------------------


def test_costs_are_summed_with_decimal_not_float():
    """Ten small calls add up exactly (the totals are strings, rounded once at the end)."""
    facts = facts_from_events(stage(ten_small_calls("0.0001")))
    assert facts[-1]["own_cost"] == "0.0010" and facts[-1]["run_cost"] == "0.0010"
    facts = facts_from_events(stage(ten_small_calls("0.0003")))
    assert facts[-1]["run_cost"] == "0.0030"


def test_sub_cent_costs_add_up_before_they_are_rounded():
    """Each call rounds to 0.0000 at 4 decimals; the sum must not be 0 * 10."""
    facts = facts_from_events(stage(ten_small_calls("0.00004")))
    assert facts[-1]["run_cost"] == "0.0004"


def test_own_cost_is_per_agent_and_run_cost_is_the_whole_request():
    facts = by_kind(facts_from_events(stage(delegated_trace())), "model_call")
    desk = [f for f in facts if f["agent"] == "desk"][-1]
    fin = [f for f in facts if f["agent"] == "finance"][-1]
    assert fin["own_cost"] == "0.0500"
    assert desk["own_cost"] == "0.1000"  # the desk's own, not including finance
    assert facts[-1]["run_cost"] == money(delegated_trace())


def test_cost_strings_have_exactly_four_decimals():
    for build in ALL_TRACES.values():
        for f in facts_from_events(stage(build())):
            for key in ("own_cost", "run_cost"):
                if key in f:
                    assert MONEY.match(f[key]), (key, f[key])


def test_run_cost_never_decreases():
    for build in ALL_TRACES.values():
        costs = [
            Decimal(f["run_cost"]) for f in facts_from_events(stage(build())) if "run_cost" in f
        ]
        assert costs == sorted(costs)


@pytest.mark.parametrize("name", sorted(ALL_TRACES))
def test_final_run_cost_recap_total_and_header_agree(name):
    trace = ALL_TRACES[name]()
    events = stage(trace)
    last = [f for f in facts_from_events(events) if "run_cost" in f]
    final = last[-1]["run_cost"] if last else "0.0000"
    assert final == recap_from_events(events)["cost_usd"] == money(trace)


def test_a_run_with_no_model_call_costs_zero():
    assert recap_from_events(stage([request()]))["cost_usd"] == "0.0000"


# --- recap -------------------------------------------------------------------------------------


def test_recap_counts_calls_delegations_denials_and_proposals():
    r = recap_from_events(stage(delegated_trace()))
    assert r["outcome"] == "ok" and r["finished"] is True
    assert r["model_calls"] == 2 and r["tool_calls"] == 1
    assert r["delegations"] == [{"from": "desk", "to": "finance", "count": 1}]
    assert r["denied"] == {"count": 0, "rules": []}
    assert r["proposals"] == 0


def test_recap_counts_parallel_delegations_separately():
    r = recap_from_events(stage(parallel_trace()))
    assert {(d["from"], d["to"], d["count"]) for d in r["delegations"]} == {
        ("desk", "finance", 1),
        ("desk", "planner", 1),
    }


def test_recap_groups_repeated_delegations_to_the_same_agent():
    trace = [
        request(),
        model_call(n=2, agent="desk"),
        tool_call(n=3, name="ask_finance", agent="desk"),
        tool_call(n=4, name="ask_finance", agent="desk"),
    ]
    assert recap_from_events(stage(trace))["delegations"] == [
        {"from": "desk", "to": "finance", "count": 2}
    ]


def test_recap_lists_each_denial_rule_once_sorted():
    trace = denied_trace() + [
        tool_call(n=6, name="propose_task_update", agent="desk", outcome="denied"),
        denial(n=7, parent="t1-t6", agent="desk", rule="closed-tasks-append-only"),
        tool_call(n=8, name="propose_task_update", agent="desk", outcome="denied"),
        denial(n=9, parent="t1-t8", agent="desk", rule="closed-tasks-append-only"),
    ]
    r = recap_from_events(stage(trace))
    assert r["denied"] == {"count": 3, "rules": ["closed-tasks-append-only", "no-agent-receipts"]}


def test_recap_counts_a_filed_proposal_but_not_a_refused_one():
    assert recap_from_events(stage(proposal_trace()))["proposals"] == 1
    refused = [request(), tool_call(n=3, name="propose_task_update", agent="desk", outcome="error")]
    assert recap_from_events(stage(refused))["proposals"] == 0


def test_recap_cost_by_agent_sums_to_the_total():
    r = recap_from_events(stage(parallel_trace()))
    assert r["cost_by_agent"] == {"desk": "0.0100", "finance": "0.0500", "planner": "0.0300"}
    assert sum(Decimal(v) for v in r["cost_by_agent"].values()) == Decimal(r["cost_usd"])


def test_recap_real_duration_is_the_root_runs_seconds():
    assert recap_from_events(stage([request(latency_ms=4000.0)]))["duration_s"] == "4.0"


def test_recap_uses_the_top_run_not_a_specialists_run():
    r = recap_from_events(stage(delegated_trace()))
    assert r["duration_s"] == "9.0"  # the desk's request, not finance's 1 s


def test_recap_of_an_unfinished_run_is_marked_so_far():
    events = [e for e in stage(delegated_trace()) if not (e.kind == "run_end" and e.parent is None)]
    r = recap_from_events(events)
    assert r["finished"] is False and r["outcome"] is None and r["duration_s"] is None


@pytest.mark.parametrize("outcome", ["ok", "error", "denied", "timeout"])
def test_recap_outcome_is_a_fixed_word(outcome):
    assert recap_from_events(stage([request(outcome=outcome)]))["outcome"] == outcome


def test_recap_of_no_events_is_empty_not_an_error():
    r = recap_from_events([])
    assert r["finished"] is False and r["model_calls"] == 0 and r["cost_usd"] == "0.0000"


# --- the allow-list: planted text never gets through -------------------------------------------


def hostile_trace():
    """Every recorded field of every span holds SECRET, including names and the rule."""
    kw = {"error": SECRET, "args": {"client": SECRET}, "meta": {"rule": SECRET, "reason": SECRET}}
    return [
        request(name=SECRET, error=SECRET, args={"q": SECRET}),
        model_call(n=2, agent=f"desk {SECRET}", cost="0.10", error=SECRET),
        tool_call(n=3, name=f"ask_{SECRET}", agent="desk", **{"error": SECRET}),
        tool_call(n=4, name=f"propose_{SECRET}", agent="desk", **kw),
        tool_call(n=5, name=SECRET, agent=SECRET, **kw),
        denial(n=6, parent="t1-t5", agent=SECRET, rule=SECRET),
    ]


def test_planted_text_never_reaches_facts_or_recap():
    events = stage(hostile_trace())
    blob = json.dumps(
        {"facts": facts_from_events(events), "recap": recap_from_events(events)}, default=str
    )
    assert SECRET not in blob and "Juniper" not in blob and "4411" not in blob


def test_every_string_in_facts_and_recap_is_a_word_an_identifier_or_a_cost():
    """The schema lint: a free-text key added later fails here."""

    def strings(node):
        if isinstance(node, str):
            yield node
        elif isinstance(node, dict):
            for k, v in node.items():
                yield from strings(k)
                yield from strings(v)
        elif isinstance(node, list):
            for item in node:
                yield from strings(item)

    allowed_words = FACT_WORDS | {"ok", "error", "denied", "timeout"}
    keys = {
        "n", "i", "agent", "kind", "name", "target", "rule", "own_cost", "run_cost", "outcome",
        "finished", "duration_s", "model_calls", "tool_calls", "delegations", "from", "to",
        "count", "cost_usd", "cost_by_agent", "denied", "rules", "proposals",
    }  # fmt: skip
    for build in [*ALL_TRACES.values(), hostile_trace]:
        events = stage(build())
        payload = {"facts": facts_from_events(events), "recap": recap_from_events(events)}
        for s in strings(payload):
            ok = s in allowed_words or s in keys or IDENT.match(s) or MONEY.match(s)
            ok = ok or re.match(r"^\d+\.\d$", s)  # duration
            assert ok, f"unexpected string in facts/recap: {s!r}"
            assert len(s) <= 40 and "\n" not in s


def test_hostile_names_come_out_as_fixed_words():
    events = stage(hostile_trace())
    agents = {f["agent"] for f in facts_from_events(events)}
    assert agents <= {"desk", "unknown"}
    assert "unknown_rule" in recap_from_events(events)["denied"]["rules"]


def test_a_forged_event_cannot_smuggle_text_because_the_type_refuses_it():
    with pytest.raises(ValidationError):
        StageEvent(
            i=0,
            trace="t1",
            span="s1",
            ts="2026-11-06T10:00:00.000Z",
            kind="run_start",
            agent=SECRET,
        )


def test_stats_never_read_the_final_answer_or_any_say():
    """Facts and recap take events only; their signatures have no text parameter."""
    import inspect

    for fn in (facts_from_events, recap_from_events):
        assert list(inspect.signature(fn).parameters) == ["events"]


# --- roster ------------------------------------------------------------------------------------


def desk_config():
    return Config.model_construct(
        agent=AgentSettings(),
        agents={
            "desk": AgentSettings(model="claude-haiku-4-5", effort="low", max_turns=6),
            "finance": AgentSettings(
                model="claude-sonnet-5-5", max_turns=8, max_cost_usd=Decimal("0.5")
            ),
        },
    )


def desk_policy():
    return Policy(
        agents={
            "desk": AgentPolicy(max_risk="read", tools=["ask_finance"]),
            "finance": AgentPolicy(max_risk="propose", tools=["list_payments", "propose_x"]),
        }
    )


def test_roster_lists_each_configured_agent_with_numbers_and_identifiers():
    roster = roster_from_config(desk_config(), desk_policy())
    assert [r["agent"] for r in roster] == ["desk", "finance"]
    desk, fin = roster
    assert desk == {
        "agent": "desk",
        "model": "claude-haiku-4-5",
        "effort": "low",
        "max_turns": 6,
        "max_cost_usd": None,
        "max_risk": "read",
        "tools": ["ask_finance"],
    }
    assert fin["max_cost_usd"] == "0.5000" and fin["max_risk"] == "propose"
    assert fin["tools"] == ["list_payments", "propose_x"]


def test_roster_of_a_single_agent_config_is_the_main_agent():
    config = Config.model_construct(agent=AgentSettings(), agents=None)
    policy = Policy(agents={"main": AgentPolicy(max_risk="read", tools=["list_clients"])})
    roster = roster_from_config(config, policy)
    assert [r["agent"] for r in roster] == ["main"] and roster[0]["tools"] == ["list_clients"]


def test_roster_marks_an_agent_without_a_policy_entry_as_unknown_not_missing():
    config = desk_config()
    policy = Policy(agents={"desk": AgentPolicy(max_risk="read", tools=["ask_finance"])})
    fin = roster_from_config(config, policy)[1]
    assert fin["max_risk"] == "unknown" and fin["tools"] == []


def test_a_hostile_config_comes_out_as_fixed_words():
    bad = AgentSettings.model_construct(
        model=f"a sentence {SECRET}", effort=SECRET, max_turns=3, max_cost_usd=None
    )
    config = Config.model_construct(agent=AgentSettings(), agents={"desk": bad, f"x {SECRET}": bad})
    policy = Policy.model_construct(
        agents={
            "desk": AgentPolicy.model_construct(
                max_risk=SECRET, tools=[f"<b>{SECRET}</b>", "list_payments"]
            )
        },
        rules={},
    )
    roster = roster_from_config(config, policy)
    blob = json.dumps(roster)
    assert SECRET not in blob and "<" not in blob and "Juniper" not in blob
    desk = roster[0]
    assert desk["model"] == "unknown" and desk["effort"] == "unknown"
    assert desk["max_risk"] == "unknown"
    assert desk["tools"] == ["unknown_tool", "list_payments"]
    assert roster[1]["agent"] == "unknown"


def test_a_model_id_with_dots_is_kept():
    s = AgentSettings(model="claude-opus-4.5")
    roster = roster_from_config(
        Config.model_construct(agent=s, agents=None),
        Policy(agents={"main": AgentPolicy(max_risk="read", tools=[])}),
    )
    assert roster[0]["model"] == "claude-opus-4.5"


def test_roster_opens_no_file(tmp_path, monkeypatch):
    """It reads the config objects it is given and nothing else."""
    import builtins

    def refuse(*a, **k):
        raise AssertionError("roster must not open files")

    monkeypatch.setattr(builtins, "open", refuse)
    roster_from_config(desk_config(), desk_policy())


# --- the model of each call --------------------------------------------------------------------


def test_a_model_call_fact_names_the_model_that_ran():
    facts = facts_from_events(stage([request(), model_call(n=2, agent="desk")]))
    (f,) = [f for f in facts if f["kind"] == "model_call"]
    assert f["name"] == "claude-sonnet-5-5"
