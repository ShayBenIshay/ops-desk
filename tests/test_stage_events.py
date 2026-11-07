"""StageEvent: the one event format shared by replay and the live view.

What these tests guard: an event can never hold free text (checked on the type itself and with
planted text for every kind), a name that is not a plain identifier is replaced, and a stored trace
maps to the events the design says.
"""

from decimal import Decimal
from typing import get_args

import pytest
from pydantic import ValidationError

from opsdesk.tracing.stage_events import KINDS, StageEvent, events_from_trace
from test_alerts import SECRET, denial, ev, model_call, request
from test_stage import delegated_trace, tool_call


def kinds(events):
    return [e.kind for e in events]


# --- the type itself ---------------------------------------------------------------------------


def _str_like(annotation) -> bool:
    if annotation is str:
        return True
    return any(_str_like(a) for a in get_args(annotation) if a is not type(None))


def test_no_field_can_hold_free_text():
    """Every string field is a Literal or has a pattern. A bare `text: str` would fail here."""
    for name, field in StageEvent.model_fields.items():
        if not _str_like(field.annotation):
            continue
        has_pattern = any(getattr(m, "pattern", None) for m in field.metadata)
        assert has_pattern, f"field '{name}' is a bare str: give it a pattern or a Literal"


def test_the_type_has_no_text_error_args_or_meta_field():
    for banned in ("text", "error", "args", "meta", "question", "message", "reason_text"):
        assert banned not in StageEvent.model_fields


def test_extra_fields_are_refused():
    base = {
        "i": 0,
        "trace": "t1",
        "span": "s1",
        "ts": "2026-11-06T10:00:00.000Z",
        "kind": "run_start",
        "agent": "desk",
    }
    StageEvent(**base)
    with pytest.raises(ValidationError):
        StageEvent(**base, text=SECRET)


def test_a_value_that_is_not_an_identifier_is_refused_by_the_type():
    with pytest.raises(ValidationError):
        StageEvent(
            i=0,
            trace="t1",
            span="s1",
            ts="2026-11-06T10:00:00.000Z",
            kind="run_start",
            agent=SECRET,
        )


def test_make_replaces_names_that_are_not_identifiers():
    e = StageEvent.make(
        0,
        "tool_start",
        trace="t1",
        span="s1",
        ts="2026-11-06T10:00:00.000Z",
        agent=f"agent {SECRET}",
        name=f"call {SECRET}",
    )
    assert (e.agent, e.name) == ("unknown", "unknown_tool")


def test_make_replaces_a_rule_and_a_target_that_are_not_identifiers():
    base = {"trace": "t1", "span": "s1", "ts": "2026-11-06T10:00:00.000Z", "agent": "desk"}
    rule = StageEvent.make(0, "needs_you", reason="denied", rule=SECRET, **base)
    target = StageEvent.make(0, "delegate_start", target=SECRET, **base)
    assert rule.rule == "unknown_rule" and target.target == "unknown"


def test_make_drops_fields_that_do_not_belong_to_the_kind():
    e = StageEvent.make(
        0,
        "run_start",
        trace="t1",
        span="s1",
        ts="2026-11-06T10:00:00.000Z",
        agent="desk",
        name="list_payments",
        rule="no-agent-receipts",
        outcome="error",
        cost_usd=Decimal("1.5"),
    )
    assert e.name is None and e.rule is None and e.outcome is None and e.cost_usd is None


def test_make_hides_a_hostile_id_behind_a_hash_and_keeps_it_stable():
    base = {"trace": "t1", "ts": "2026-11-06T10:00:00.000Z", "agent": "desk"}
    a = StageEvent.make(0, "run_start", span=SECRET, **base)
    b = StageEvent.make(1, "run_end", span=SECRET, **base)
    assert SECRET not in a.span and a.span == b.span


def test_make_fixes_a_bad_timestamp():
    e = StageEvent.make(0, "run_start", trace="t1", span="s1", ts=SECRET, agent="desk")
    assert SECRET not in e.ts


def test_cost_is_a_plain_number_string():
    e = StageEvent.make(
        0,
        "turn_end",
        trace="t1",
        span="s1",
        ts="2026-11-06T10:00:00.000Z",
        agent="desk",
        cost_usd=Decimal("0.0123456789"),
    )
    assert e.cost_usd == "0.01234568"
    assert Decimal(e.cost_usd) > 0


def test_an_unknown_kind_is_refused():
    with pytest.raises(ValueError):
        StageEvent.make(0, "mystery", trace="t1", span="s1", ts="x", agent="desk")


def test_the_wire_format_round_trips():
    e = StageEvent.make(
        3,
        "needs_you",
        trace="t_abc",
        span="s_1",
        parent="s_0",
        ts="2026-11-06T10:00:00.000+00:00",
        agent="planner",
        reason="proposal",
        name="propose_task_update",
    )
    assert StageEvent.model_validate_json(e.model_dump_json()) == e


# --- mapping from a stored trace ---------------------------------------------------------------


def test_a_simple_request_maps_to_run_turn_run():
    events = events_from_trace([request(), model_call(n=2, cost="0.10")])
    assert kinds(events) == ["run_start", "turn_start", "turn_end", "run_end"]
    assert events[2].cost_usd == "0.10000000"
    assert [e.i for e in events] == [0, 1, 2, 3]


def test_a_tool_call_maps_to_tool_start_and_end_with_its_outcome():
    events = events_from_trace([request(), tool_call(n=2, agent="finance", outcome="error")])
    assert kinds(events)[1:3] == ["tool_start", "tool_end"]
    assert events[2].outcome == "error" and events[1].name == "list_payments"


def test_a_delegation_nests_the_specialists_events_inside_it():
    events = events_from_trace(delegated_trace())
    k = kinds(events)
    assert k[:3] == ["run_start", "turn_start", "turn_end"]
    start, end = k.index("delegate_start"), k.index("delegate_end")
    inner = k[start + 1 : end]
    assert inner[0] == "run_start" and "tool_start" in inner and inner[-1] == "run_end"
    assert events[start].target == "finance" and events[start].agent == "desk"


def test_only_the_top_request_has_no_parent():
    events = events_from_trace(delegated_trace())
    starts = [e for e in events if e.kind == "run_start"]
    assert starts[0].parent is None and starts[1].parent is not None


def test_a_denial_is_needs_you_with_the_rule_and_comes_inside_its_tool_call():
    t = [request(), tool_call(n=3, outcome="denied"), denial(n=4, rule="no-agent-receipts")]
    events = events_from_trace(t)
    k = kinds(events)
    assert k.index("tool_start") < k.index("needs_you") < k.index("tool_end")
    needs = events[k.index("needs_you")]
    assert (needs.reason, needs.rule) == ("denied", "no-agent-receipts")


def test_an_allowed_policy_decision_makes_no_event():
    allow = ev(
        span="t1-a",
        seq=4,
        kind="policy_decision",
        name="allow",
        parent_span_id="t1-t3",
        outcome="ok",
    )
    assert "needs_you" not in kinds(events_from_trace([request(), tool_call(n=3), allow]))


def test_a_filed_proposal_is_needs_you_after_its_tool_end():
    t = [request(), tool_call(n=2, name="propose_task_update", agent="planner")]
    events = events_from_trace(t)
    assert kinds(events)[-3:] == ["tool_end", "needs_you", "run_end"]
    needs = events[-2]
    assert (needs.reason, needs.name, needs.agent) == ("proposal", "propose_task_update", "planner")


def test_a_refused_proposal_is_not_needs_you():
    t = [request(), tool_call(n=2, name="propose_task_update", outcome="error")]
    assert "needs_you" not in kinds(events_from_trace(t))


def test_siblings_are_ordered_by_start_time_not_file_order():
    late = tool_call(n=3, name="second_tool", ts="2026-11-06T10:00:02.000Z")
    early = tool_call(n=2, name="first_tool", ts="2026-11-06T10:00:01.000Z")
    events = events_from_trace([request(), late, early])
    names = [e.name for e in events if e.kind == "tool_start"]
    assert names == ["first_tool", "second_tool"]


def test_a_span_whose_parent_is_missing_is_played_at_the_top_level():
    events = events_from_trace([tool_call(n=2)])  # its request is not in the file
    assert kinds(events) == ["tool_start", "tool_end"] and events[0].parent is None


# --- planted text, for every kind ---------------------------------------------------------------

HOSTILE = {
    "run_start": [request(name=SECRET, args={"question": SECRET}, error=SECRET)],
    "run_end": [request(name=SECRET, outcome="error", error=SECRET, meta={"note": SECRET})],
    "turn_start": [request(), model_call(n=2, name=SECRET, error=SECRET)],
    "turn_end": [request(), model_call(n=2, outcome="error", error=SECRET)],
    "tool_start": [request(), tool_call(n=2, name=f"call {SECRET}", args={"client": SECRET})],
    "tool_end": [
        request(),
        tool_call(n=2, name="list_payments", error=SECRET, meta={"reason": SECRET}),
    ],
    "delegate_start": [request(), tool_call(n=2, name=f"ask_{SECRET}", args={"q": SECRET})],
    "delegate_end": [
        request(),
        tool_call(n=2, name="ask_finance", error=SECRET, outcome="error", agent=f"a {SECRET}"),
    ],
    "needs_you": [
        request(),
        tool_call(n=3, name=f"propose_{SECRET}", agent=f"agent {SECRET}"),
        tool_call(n=4, outcome="denied"),
        denial(n=5, rule=SECRET, parent="t1-t4"),
    ],
}


def test_every_kind_has_a_hostile_fixture():
    assert set(HOSTILE) == set(get_args(KINDS))


@pytest.mark.parametrize("kind", sorted(HOSTILE))
def test_no_recorded_text_reaches_an_event_of_this_kind(kind):
    events = events_from_trace(HOSTILE[kind])
    assert kind in kinds(events), f"the {kind} fixture does not produce a {kind} event"
    blob = " ".join(e.model_dump_json() for e in events)
    assert "Juniper" not in blob and "4411" not in blob and SECRET not in blob


def test_every_string_in_an_event_is_short_and_plain():
    all_events = [e for trace in HOSTILE.values() for e in events_from_trace(trace)]
    all_events += events_from_trace(delegated_trace())
    for e in all_events:
        for key, value in e.model_dump().items():
            if isinstance(value, str):
                assert len(value) <= 40 and "\n" not in value, key


# --- the model id on turn events ---------------------------------------------------------------

BASE = {"trace": "t1", "span": "s1", "ts": "2026-11-06T10:00:00.000Z", "agent": "desk"}


@pytest.mark.parametrize("kind", ["turn_start", "turn_end"])
def test_a_turn_carries_the_model_id_including_dots(kind):
    assert StageEvent.make(0, kind, name="claude-opus-4.5", **BASE).name == "claude-opus-4.5"


@pytest.mark.parametrize("kind", ["turn_start", "turn_end"])
def test_a_model_name_that_is_not_an_id_becomes_a_fixed_word(kind):
    for bad in (SECRET, "a sentence", "<b>x</b>", "x" * 80, "Claude", ""):
        assert StageEvent.make(0, kind, name=bad, **BASE).name == "unknown_model"


def test_a_tool_name_still_may_not_contain_dots():
    assert StageEvent.make(0, "tool_start", name="list.payments", **BASE).name == "unknown_tool"


def test_a_trace_maps_the_model_call_name_onto_both_turn_events():
    events = events_from_trace([request(), model_call(n=2)])
    turns = [e for e in events if e.kind in ("turn_start", "turn_end")]
    assert [e.name for e in turns] == ["claude-sonnet-5-5", "claude-sonnet-5-5"]


def test_a_hostile_model_name_in_a_trace_is_replaced():
    events = events_from_trace([request(), model_call(n=2, name=f"model {SECRET}")])
    assert {e.name for e in events if e.kind.startswith("turn_")} == {"unknown_model"}
