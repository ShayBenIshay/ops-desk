"""The replay stage's scene script (trace -> timed steps).

What these tests guard: the browser gets only allow-listed words (agent, tool and rule names that
look like identifiers, fixed phrases, numbers), never text from a question, an error, arguments or a
tool result; and the mapping from spans to steps is the one the design says.
"""

from decimal import Decimal

import pytest

from opsdesk.web.stage import build_scene
from test_alerts import SECRET, denial, ev, model_call, request


def tool_call(trace="t1", n=3, name="list_payments", **kw):
    return ev(
        trace=trace,
        span=f"{trace}-t{n}",
        seq=n,
        kind="tool_call",
        parent_span_id=f"{trace}-req",
        name=name,
        **kw,
    )


def steps(events, prefix="t1"):
    return build_scene(events, prefix)["steps"]


def of(all_steps, do):
    return [s for s in all_steps if s["do"] == do]


def delegated_trace():
    """desk -> ask_finance -> finance's own request -> finance reads payments."""
    return [
        request(name="ask:aaaa", latency_ms=9000.0),
        model_call(n=2, agent="desk"),
        tool_call(n=3, name="ask_finance", agent="desk"),
        ev(
            span="t1-fin",
            seq=4,
            kind="request",
            agent="finance",
            name="ask:bbbb",
            parent_span_id="t1-t3",
        ),
        ev(
            span="t1-fm",
            seq=5,
            kind="model_call",
            agent="finance",
            name="claude-sonnet-5-5",
            parent_span_id="t1-fin",
            cost_usd=Decimal("0.05"),
        ),
        ev(
            span="t1-ft",
            seq=6,
            kind="tool_call",
            agent="finance",
            name="list_payments",
            parent_span_id="t1-fin",
        ),
    ]


# --- mapping -----------------------------------------------------------------------------------


def test_a_request_opens_with_the_desk_saying_new_request():
    first = steps([request()])[0]
    assert first["actor"] == "desk" and first["do"] == "say" and first["text"] == "New request"


def test_a_delegation_walks_the_desk_to_the_specialist_and_the_specialist_works():
    s = steps(delegated_trace())
    walks = [(x["actor"], x["to"]) for x in of(s, "walk")]
    assert ("desk", "finance") in walks
    work = of(s, "work")
    assert {"actor": "finance", "label": "list_payments"}.items() <= work[-1].items()
    # the walk comes before the specialist's work
    assert s.index(of(s, "walk")[0]) < s.index(work[-1])


def test_a_model_call_is_a_thinking_step_for_its_agent():
    t = of(steps([request(), model_call(n=2)]), "think")
    assert len(t) == 1 and t[0]["actor"] == "desk"


def test_an_actor_does_not_walk_to_where_it_already_is():
    s = steps([request(), tool_call(n=2, agent="finance"), tool_call(n=3, agent="finance")])
    assert len([w for w in of(s, "walk") if w["actor"] == "finance"]) <= 1


def test_the_desk_walks_back_to_its_own_place_after_a_delegation():
    s = steps(delegated_trace() + [model_call(n=7, agent="desk")])
    walks = [(x["actor"], x["to"]) for x in of(s, "walk")]
    assert walks[-1] == ("desk", "desk")


def test_a_filed_proposal_sends_a_paper_to_the_outbox():
    ev_ = [request(), tool_call(n=2, name="propose_task_update", agent="planner")]
    papers = of(steps(ev_), "paper")
    assert len(papers) == 1 and papers[0]["actor"] == "planner" and papers[0]["to"] == "outbox"


def test_a_refused_proposal_sends_no_paper_but_a_sad_emote():
    ev_ = [
        request(),
        tool_call(n=2, name="propose_task_update", agent="planner", outcome="error"),
    ]
    s = steps(ev_)
    assert of(s, "paper") == [] and of(s, "emote")[0]["emote"] == "sad"


def test_a_policy_denial_brings_the_guard_with_the_rule_name():
    ev_ = [
        request(),
        tool_call(n=3, outcome="denied"),
        denial(n=4, rule="no-agent-receipts", parent="t1-t3"),
    ]
    guard = of(steps(ev_), "guard")
    assert len(guard) == 1 and guard[0]["rule"] == "no-agent-receipts"


def test_an_allowed_policy_decision_shows_nothing():
    allow = ev(
        span="t1-a",
        seq=4,
        kind="policy_decision",
        name="allow",
        parent_span_id="t1-t3",
        outcome="ok",
    )
    assert of(steps([request(), tool_call(n=3), allow]), "guard") == []


def test_a_timeout_or_error_ends_with_a_sad_emote():
    for outcome in ("error", "timeout"):
        s = steps([request(), model_call(n=2, outcome=outcome)])
        assert of(s, "emote")[0]["emote"] == "sad"


def test_coins_follow_model_cost_as_a_running_string_total():
    s = steps([request(), model_call(n=2, cost="0.10"), model_call(n=3, cost="0.0250")])
    totals = [x["total_usd"] for x in of(s, "coins")]
    assert totals == ["0.1000", "0.1250"]


def test_steps_are_in_time_order_and_never_overlap():
    s = steps(delegated_trace())
    clock = 0.0
    for step in s:
        assert step["t"] >= clock - 1e-9 and step["dur"] > 0
        clock = step["t"] + step["dur"]


def test_an_unknown_tool_name_still_makes_a_working_step():
    s = steps([request(), tool_call(n=2, name="brand_new_tool", agent="planner")])
    assert of(s, "work")[0]["label"] == "brand_new_tool"


def test_an_unknown_agent_is_its_own_actor():
    s = steps([request(), tool_call(n=2, agent="comms", name="list_things")])
    assert of(s, "work")[0]["actor"] == "comms"


def test_children_are_ordered_by_start_time_not_file_order():
    late = tool_call(n=3, name="second_tool", ts="2026-11-06T10:00:02.000Z")
    early = tool_call(n=2, name="first_tool", ts="2026-11-06T10:00:01.000Z")
    labels = [x["label"] for x in of(steps([request(), late, early]), "work")]
    assert labels == ["first_tool", "second_tool"]


def test_the_summary_carries_totals_for_the_title():
    scene = build_scene(delegated_trace(), "t1")
    assert scene["trace_id"] == "t1"
    assert scene["summary"]["cost_usd"] == "0.1500"  # one desk call (0.10) + finance (0.05)
    assert scene["summary"]["outcome"] == "ok"


def test_an_unknown_trace_raises_lookup_error():
    with pytest.raises(LookupError):
        build_scene([request()], "nope")


# --- privacy -----------------------------------------------------------------------------------


def strings(value):
    """Every string anywhere in a JSON-like value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)


def hostile_trace():
    return [
        request(name=SECRET, args={"question": SECRET}, error=SECRET),
        model_call(n=2, outcome="error", error=SECRET),
        tool_call(
            n=3,
            name="ask_finance",
            args={"client": SECRET},
            error=SECRET,
            outcome="denied",
            meta={"reason": SECRET, "note": SECRET},
        ),
        denial(n=4, rule=SECRET, parent="t1-t3"),  # a rule field holding free text
        tool_call(n=5, name=f"call {SECRET}", agent=f"agent {SECRET}"),  # a made-up tool/agent
    ]


def test_no_recorded_text_reaches_the_scene():
    scene = build_scene(hostile_trace(), "t1")
    blob = " ".join(strings(scene))
    assert "Juniper" not in blob and "4411" not in blob and SECRET not in blob


def test_names_that_are_not_plain_identifiers_are_replaced():
    scene = build_scene(hostile_trace(), "t1")
    labels = [s.get("label") for s in scene["steps"] if s["do"] == "work"]
    assert "unknown_tool" in labels
    actors = {s["actor"] for s in scene["steps"]}
    assert "unknown" in actors
    rules = [s["rule"] for s in scene["steps"] if s["do"] == "guard"]
    assert rules == ["unknown_rule"]


def test_every_string_in_a_scene_is_short_and_plain():
    scene = build_scene(delegated_trace() + hostile_trace()[1:], "t1")
    for text in strings(scene["steps"]):
        assert len(text) <= 40 and "\n" not in text


# --- the shared reducer (events -> steps) -------------------------------------------------------

from opsdesk.tracing.stage_events import StageEvent, events_from_trace  # noqa: E402
from opsdesk.web.stage import steps_from_events  # noqa: E402


def stage_event(i, kind, agent="desk", **kw):
    return StageEvent.make(
        i, kind, trace="t1", span=f"s{i}", ts="2026-11-06T10:00:00.000Z", agent=agent, **kw
    )


def test_two_delegations_in_flight_walk_the_desk_only_to_the_first():
    events = [
        stage_event(0, "run_start"),
        stage_event(1, "delegate_start", target="finance"),
        stage_event(2, "delegate_start", target="planner"),
        stage_event(3, "delegate_end", target="finance", outcome="ok"),
        stage_event(4, "delegate_end", target="planner", outcome="ok"),
    ]
    s = steps_from_events(events)
    assert [(x["actor"], x["to"]) for x in of(s, "walk")] == [("desk", "finance")]
    says = [x["text"] for x in of(s, "say")]
    assert says == ["New request", "Asking finance", "Asking planner"]


def test_a_second_delegation_after_the_first_ended_walks_again():
    events = [
        stage_event(0, "run_start"),
        stage_event(1, "delegate_start", target="finance"),
        stage_event(2, "delegate_end", target="finance", outcome="ok"),
        stage_event(3, "delegate_start", target="planner"),
        stage_event(4, "delegate_end", target="planner", outcome="ok"),
    ]
    walks = [(x["actor"], x["to"]) for x in of(steps_from_events(events), "walk")]
    assert walks == [("desk", "finance"), ("desk", "planner")]


@pytest.mark.parametrize("trace", ["delegated", "hostile"])
def test_steps_of_a_shorter_event_list_are_a_prefix_of_the_longer_one(trace):
    """What live relies on: a step, once shown, never changes when later events arrive."""
    events = events_from_trace(delegated_trace() if trace == "delegated" else hostile_trace())
    full = steps_from_events(events)
    for k in range(len(events) + 1):
        part = steps_from_events(events[:k])
        assert part == full[: len(part)]


def test_build_scene_is_the_reducer_applied_to_the_traces_events():
    scene = build_scene(delegated_trace(), "t1")
    assert scene["steps"] == steps_from_events(events_from_trace(delegated_trace()))


def test_a_run_end_alone_makes_no_step():
    assert steps_from_events([stage_event(0, "run_end", outcome="ok")]) == []
