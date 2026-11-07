"""Speak steps: the question and answer bubbles, and tool phrases, built by the shared reducer.

What these tests guard: a say is placed by its anchor (the question before its run starts, the
answer before it ends) the same way in replay and live; scenes only ever grow; record text appears
in speak steps and nowhere else in a scene; with the text channel off a scene is exactly as before.
"""

import pytest

from opsdesk.tracing import MemorySink, Tracer
from opsdesk.tracing.cost import PriceTable
from opsdesk.tracing.stage_events import StageEvent, events_from_trace
from opsdesk.tracing.stage_live import (
    StageEmitter,
    live_dir,
    read_run,
    transcripts_dir,
)
from opsdesk.tracing.stage_text import Say
from opsdesk.web.stage import build_scene, steps_from_events
from test_alerts import SECRET, model_call, request
from test_stage import delegated_trace, of, tool_call
from test_stage_capture import ANSWER, QUESTION, conversation

TS = "2026-11-06T10:00:00.000Z"


def event(i, kind, agent="desk", span=None, **kw):
    return StageEvent.make(i, kind, trace="t1", span=span or f"s{i}", ts=TS, agent=agent, **kw)


def said(i, kind, span, speaker, to, text):
    return Say.make(i, kind, trace="t1", span=span, ts=TS, speaker=speaker, to=to, text=text)


def one_run_events():
    return [event(1, "run_start", span="r1"), event(3, "run_end", span="r1", outcome="ok")]


def one_run_says():
    return [
        said(0, "ask", "r1", "you", "desk", QUESTION),
        said(2, "answer", "r1", "desk", "you", ANSWER),
    ]


# --- mapping -----------------------------------------------------------------------------------


def test_the_question_replaces_new_request_and_the_answer_follows():
    steps = steps_from_events(one_run_events(), says=one_run_says())
    assert of(steps, "say") == []  # no fixed "New request" bubble
    ask, answer = of(steps, "speak")
    assert (ask["kind"], ask["speaker"], ask["to"], ask["actor"]) == ("ask", "you", "desk", "desk")
    assert ask["text"] == "You: " + QUESTION and ask["log"] == QUESTION
    assert (answer["kind"], answer["actor"], answer["to"]) == ("answer", "desk", "you")
    assert answer["text"] == ANSWER and answer["log"] == ANSWER


def test_without_a_question_the_fixed_new_request_bubble_stays():
    steps = steps_from_events(one_run_events(), says=[])
    assert [s["text"] for s in of(steps, "say")] == ["New request"]


def test_with_no_text_channel_a_scene_is_exactly_what_it_was():
    events = events_from_trace(delegated_trace())
    assert steps_from_events(events) == steps_from_events(events, "compressed", None)
    assert of(steps_from_events(events), "speak") == []


def test_a_conversation_reads_in_order_you_desk_finance_and_back():
    tracer = Tracer(MemorySink(), prices=PriceTable.load())
    top, _, _ = conversation(tracer)  # (no emitter: build the records by hand below)
    events = [
        event(1, "run_start", span="r1"),
        event(2, "delegate_start", span="d1", target="finance"),
        event(4, "run_start", agent="finance", span="r2", parent="d1"),
        event(6, "run_end", agent="finance", span="r2", outcome="ok"),
        event(7, "delegate_end", span="d1", target="finance", outcome="ok"),
        event(9, "run_end", span="r1", outcome="ok"),
    ]
    says = [
        said(0, "ask", "r1", "you", "desk", "How much does Juniper owe?"),
        said(3, "ask", "r2", "desk", "finance", "Balance for Juniper, October?"),
        said(5, "answer", "r2", "finance", "desk", "1,500 ILS"),
        said(8, "answer", "r1", "desk", "you", "Juniper owes 1,500 ILS."),
    ]
    steps = steps_from_events(events, says=says)
    spoken = [(s["actor"], s["to"], s["text"]) for s in of(steps, "speak")]
    assert spoken == [
        ("desk", "desk", "You: How much does Juniper owe?"),
        ("desk", "finance", "Balance for Juniper, October?"),
        ("finance", "desk", "1,500 ILS"),
        ("desk", "you", "Juniper owes 1,500 ILS."),
    ]
    assert top.trace_id  # the helper ran


def test_a_say_for_a_run_that_is_not_in_the_events_is_ignored():
    stray = [said(0, "ask", "elsewhere", "you", "desk", "orphan")]
    assert of(steps_from_events(one_run_events(), says=stray), "speak") == []


def test_an_empty_say_makes_no_bubble():
    says = [said(0, "ask", "r1", "you", "desk", "   ")]
    assert of(steps_from_events(one_run_events(), says=says), "speak") == []


def test_a_long_text_has_a_short_bubble_and_the_full_log():
    long_text = "word " * 400
    steps = steps_from_events(
        one_run_events(), says=[said(0, "ask", "r1", "you", "desk", long_text)]
    )
    [ask] = of(steps, "speak")
    assert len(ask["text"]) <= 130 and ask["text"].endswith("…")
    assert ask["log"] == long_text.strip() or ask["log"].startswith("word word")
    assert len(ask["log"]) <= 4000


def test_a_speak_step_lasts_long_enough_to_read_and_the_actor_does_one_thing_at_a_time():
    steps = steps_from_events(one_run_events(), says=one_run_says())
    ask, answer = of(steps, "speak")
    assert ask["dur"] == 1.6 and answer["t"] >= ask["t"] + ask["dur"]


def test_realtime_places_a_speak_step_at_its_events_time_and_queues_the_same_actor():
    events = [
        StageEvent.make(
            1, "run_start", trace="t1", span="r1", ts="2026-11-06T10:00:00.000Z", agent="desk"
        ),
        StageEvent.make(
            3,
            "run_end",
            trace="t1",
            span="r1",
            ts="2026-11-06T10:00:00.300Z",
            agent="desk",
            outcome="ok",
        ),
    ]
    steps = steps_from_events(events, "realtime", says=one_run_says())
    ask, answer = of(steps, "speak")
    assert ask["t"] == 0 and answer["t"] == pytest.approx(1.6)  # waits for the desk to finish


# --- tool phrases ------------------------------------------------------------------------------


def test_with_text_on_tool_steps_use_human_phrases():
    events = events_from_trace([request(), tool_call(n=2, name="list_payments", agent="finance")])
    labels = [s["label"] for s in of(steps_from_events(events, says=[]), "work")]
    assert labels == ["Looking up payments"]


def test_with_text_off_tool_steps_keep_the_plain_name():
    events = events_from_trace([request(), tool_call(n=2, name="list_payments", agent="finance")])
    assert [s["label"] for s in of(steps_from_events(events), "work")] == ["list_payments"]


def test_a_hostile_tool_name_still_becomes_the_generic_phrase():
    events = events_from_trace([request(), tool_call(n=2, name=f"list_{SECRET}")])
    assert [s["label"] for s in of(steps_from_events(events, says=[]), "work")] == [
        "Using unknown_tool"
    ]


# --- scenes only grow --------------------------------------------------------------------------


def test_a_scene_built_from_a_shorter_run_is_a_prefix_of_the_full_one(tmp_path):
    trace_dir = tmp_path / "traces"
    emitter = StageEmitter(live_dir(trace_dir), text_directory=transcripts_dir(trace_dir))
    tracer = Tracer(MemorySink(), prices=PriceTable.load(), observers=[emitter])
    top, _, _ = conversation(tracer)
    events, says = read_run(live_dir(trace_dir), transcripts_dir(trace_dir), top.trace_id)
    full = steps_from_events(events, "realtime", says=says)
    assert len(of(full, "speak")) == 4
    total = len(events) + len(says)
    for cut in range(total + 1):  # a reader that has seen the first `cut` lines of the run
        part = steps_from_events(
            [e for e in events if e.i < cut], "realtime", says=[s for s in says if s.i < cut]
        )
        for mine, final in zip(part, full, strict=False):
            if mine["dur"] is None:
                mine, final = {**mine, "dur": 0}, {**final, "dur": 0}
            assert mine == final, f"cut at {cut}"
        assert len(part) <= len(full)


def test_replay_and_live_make_the_same_speak_steps(tmp_path):
    trace_dir = tmp_path / "traces"
    sink = MemorySink()
    emitter = StageEmitter(live_dir(trace_dir), text_directory=transcripts_dir(trace_dir))
    tracer = Tracer(sink, prices=PriceTable.load(), observers=[emitter])
    top, _, _ = conversation(tracer)
    live_events, says = read_run(live_dir(trace_dir), transcripts_dir(trace_dir), top.trace_id)
    replay = steps_from_events(
        events_from_trace([e for e in sink.events if e.trace_id == top.trace_id]),
        says=says,
    )
    live = steps_from_events(live_events, says=says)

    def shape(steps):
        return [(s["actor"], s["do"], s.get("text"), s.get("log")) for s in steps]

    assert shape(replay) == shape(live)


def test_build_scene_adds_speak_steps_only_when_says_are_given():
    trace = [request(), model_call(n=2)]
    spans = {e.span_id: e.span_id for e in trace}
    says = [said(0, "ask", spans["t1-req"], "you", "desk", "hello there")]
    with_text = build_scene(trace, "t1", says=says)
    without = build_scene(trace, "t1")
    assert [s["text"] for s in of(with_text["steps"], "speak")] == ["You: hello there"]
    assert of(without["steps"], "speak") == []


# --- record text stays in speak steps ----------------------------------------------------------


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)


def test_planted_text_appears_in_speak_steps_and_nowhere_else_in_a_scene():
    events = [
        event(1, "run_start", span="r1"),
        event(2, "tool_start", span="t1", name="list_payments"),
        event(3, "tool_end", span="t1", name="list_payments", outcome="ok"),
        event(4, "needs_you", span="n1", reason="denied", rule="no-agent-receipts"),
        event(6, "run_end", span="r1", outcome="ok"),
    ]
    says = [
        said(0, "ask", "r1", "you", "desk", f"ask {SECRET}"),
        said(5, "answer", "r1", "desk", "you", f"answer {SECRET}"),
    ]
    steps = steps_from_events(events, says=says)
    carriers = [s for s in steps if any("Juniper" in x for x in strings(s))]
    assert carriers and all(s["do"] == "speak" for s in carriers)
    others = [s for s in steps if s["do"] != "speak"]
    assert not any("Juniper" in x or "4411" in x for s in others for x in strings(s))
