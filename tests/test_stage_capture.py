"""Capturing the text channel: the question and answer of every run, written once, in order.

What these tests guard: the trace files do not change; the live event file stays text-free while the
transcript holds the text; both share one gapless sequence; the reader never shows a say out of
order; a broken disk or a switched-off channel can never fail or slow a run.
"""

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from opsdesk.agent.testing import ScriptedLLM, text_response, tool_response
from opsdesk.app import build_agent
from opsdesk.tracing import JsonlSink, MemorySink, Tracer
from opsdesk.tracing.cost import PriceTable
from opsdesk.tracing.stage_live import (
    StageEmitter,
    live_dir,
    read_live,
    read_run,
    read_say,
    transcripts_dir,
)
from test_alerts import SECRET
from test_desk import HAIKU, SONNET, config, llms  # noqa: F401 - `config` is a fixture

QUESTION = "What does Juniper Cafe owe us for October?"
ANSWER = "Juniper Cafe owes 1,500 ILS for invoice 4411."


def rig(tmp_path, *, text=True, live=True, sink=None):
    trace_dir = tmp_path / "traces"
    emitter = StageEmitter(
        live_dir(trace_dir) if live else None,
        text_directory=transcripts_dir(trace_dir) if text else None,
    )
    tracer = Tracer(sink or MemorySink(), prices=PriceTable.load(), observers=[emitter])
    return tracer, emitter, trace_dir


def conversation(tracer, *, question=QUESTION, answer=ANSWER):
    """you -> desk -> finance, finance answers, desk answers."""
    with tracer.span("request", "desk", "ask:1", stage_text=question) as top:
        with tracer.span("tool_call", "desk", "ask_finance", parent=top) as ask:
            with tracer.span(
                "request", "finance", "ask:2", stage_text="Balance for Juniper Cafe, October?"
            ) as inner:
                inner.stage_answer = answer
        top.stage_answer = "Finance says: " + answer
    return top, ask, inner


# --- what is written ---------------------------------------------------------------------------


def test_a_conversation_leaves_four_says_in_order(tmp_path):
    tracer, _, trace_dir = rig(tmp_path)
    top, _, _ = conversation(tracer)
    says = read_say(transcripts_dir(trace_dir), top.trace_id)
    assert [(s.kind, s.speaker, s.to) for s in says] == [
        ("ask", "you", "desk"),
        ("ask", "desk", "finance"),
        ("answer", "finance", "desk"),
        ("answer", "desk", "you"),
    ]
    assert says[0].text == QUESTION and says[2].text == ANSWER


def test_the_ask_is_written_before_its_run_start_and_the_answer_before_its_run_end(tmp_path):
    tracer, _, trace_dir = rig(tmp_path)
    top, _, _ = conversation(tracer)
    events, says = read_run(live_dir(trace_dir), transcripts_dir(trace_dir), top.trace_id)
    order = sorted(
        [(e.i, f"event:{e.kind}:{e.span}") for e in events]
        + [(s.i, f"say:{s.kind}:{s.span}") for s in says]
    )
    names = [n for _, n in order]
    for span in (top.span_id,):
        assert names.index(f"say:ask:{span}") + 1 == names.index(f"event:run_start:{span}")
        assert names.index(f"say:answer:{span}") + 1 == names.index(f"event:run_end:{span}")


def test_the_combined_sequence_has_no_gaps(tmp_path):
    tracer, _, trace_dir = rig(tmp_path)
    top, _, _ = conversation(tracer)
    events, says = read_run(live_dir(trace_dir), transcripts_dir(trace_dir), top.trace_id)
    assert sorted([e.i for e in events] + [s.i for s in says]) == list(
        range(len(events) + len(says))
    )


def test_the_live_event_file_stays_text_free_and_the_transcript_holds_the_text(tmp_path):
    tracer, _, trace_dir = rig(tmp_path)
    top, _, _ = conversation(tracer)
    live_text = (live_dir(trace_dir) / f"{top.trace_id}.stage.jsonl").read_text(encoding="utf-8")
    say_text = (transcripts_dir(trace_dir) / f"{top.trace_id}.say.jsonl").read_text(
        encoding="utf-8"
    )
    assert "Juniper" not in live_text and "4411" not in live_text
    assert "Juniper" in say_text and "4411" in say_text


def test_a_run_without_text_writes_no_says_and_a_run_that_stopped_has_a_fixed_phrase(tmp_path):
    tracer, _, trace_dir = rig(tmp_path)
    with tracer.span("request", "desk", "ask:1") as top:  # no question given
        pass
    assert read_say(transcripts_dir(trace_dir), top.trace_id) == []
    with tracer.span("request", "desk", "ask:2", stage_text="q") as second:
        second.stage_answer = "stopped: budget"
    assert [s.text for s in read_say(transcripts_dir(trace_dir), second.trace_id)] == [
        "q",
        "stopped: budget",
    ]


def test_state_for_a_finished_run_is_forgotten(tmp_path):
    tracer, emitter, _ = rig(tmp_path)
    conversation(tracer)
    assert emitter.open_runs() == 0 and emitter.remembered_runs() == 0


# --- switches ----------------------------------------------------------------------------------


def test_with_text_off_nothing_is_written_to_the_transcript_folder(tmp_path):
    tracer, _, trace_dir = rig(tmp_path, text=False)
    top, _, _ = conversation(tracer)
    assert not transcripts_dir(trace_dir).exists()
    kinds = [e.kind for e in read_live(live_dir(trace_dir), top.trace_id)]
    assert "run_start" in kinds  # the live events still flow


def test_with_live_off_only_the_transcript_is_written(tmp_path):
    tracer, _, trace_dir = rig(tmp_path, live=False)
    top, _, _ = conversation(tracer)
    assert not live_dir(trace_dir).exists()
    assert len(read_say(transcripts_dir(trace_dir), top.trace_id)) == 4


# --- the trace files are untouched -------------------------------------------------------------


def _normalised(path):
    text = path.read_text(encoding="utf-8")
    seen: dict[str, str] = {}

    def stable(m):
        return seen.setdefault(m.group(0), f"<id{len(seen)}>")

    text = re.sub(r"\b[ts]_[0-9a-f]{8,12}\b", stable, text)
    text = re.sub(r'"ts":"[^"]*"', '"ts":"-"', text)
    return re.sub(r'"latency_ms":[0-9.]+', '"latency_ms":0', text)


def test_trace_files_are_identical_with_the_text_channel_and_hold_none_of_its_text(tmp_path):
    plain = tmp_path / "plain"
    watched = tmp_path / "watched"
    conversation(Tracer(JsonlSink(plain), prices=PriceTable.load()))
    tracer, _, _ = rig(tmp_path, sink=JsonlSink(watched))
    conversation(tracer)
    [a] = plain.glob("*.trace.jsonl")
    [b] = watched.glob("*.trace.jsonl")
    assert _normalised(a) == _normalised(b)
    assert "Juniper" not in b.read_text(encoding="utf-8")


def test_the_transcript_folder_is_not_read_as_a_trace(tmp_path):
    from opsdesk.tracing.sinks import read_events

    tracer, _, trace_dir = rig(tmp_path, sink=JsonlSink(tmp_path / "traces"))
    conversation(tracer)
    assert {e.kind for e in read_events(trace_dir)} <= {
        "request",
        "model_call",
        "tool_call",
        "policy_decision",
    }


# --- it can never break or slow a run ----------------------------------------------------------


def test_a_transcript_folder_that_cannot_be_created_does_not_fail_the_run(tmp_path):
    blocker = tmp_path / "traces"
    blocker.write_text("a file where the folder should be", encoding="utf-8")
    sink = MemorySink()
    emitter = StageEmitter(None, text_directory=blocker / "transcripts")
    tracer = Tracer(sink, prices=PriceTable.load(), observers=[emitter])
    top, _, _ = conversation(tracer)
    assert [e for e in sink.events if e.trace_id == top.trace_id and e.kind == "request"]
    assert emitter.disabled


def test_a_failed_write_gives_its_index_back_so_there_is_no_gap(tmp_path, monkeypatch):
    tracer, emitter, trace_dir = rig(tmp_path)
    real = emitter._append
    state = {"n": 0}

    def flaky(path, line):
        state["n"] += 1
        if state["n"] == 3:  # one isolated failure
            raise OSError("busy")
        real(path, line)

    monkeypatch.setattr(emitter, "_append", flaky)
    top, _, _ = conversation(tracer)
    events, says = read_run(live_dir(trace_dir), transcripts_dir(trace_dir), top.trace_id)
    seen = sorted([e.i for e in events] + [s.i for s in says])
    assert seen == list(range(len(seen)))  # shorter, but gapless
    assert not emitter.disabled


def test_parallel_delegations_keep_one_gapless_sequence(tmp_path):
    tracer, _, trace_dir = rig(tmp_path)
    with tracer.span("request", "desk", "ask:1", stage_text="q") as top:

        def delegate(n):
            with tracer.span("tool_call", "desk", f"ask_s{n}", parent=top) as ask:
                with tracer.span("request", f"s{n}", "x", parent=ask, stage_text=f"q{n}") as r:
                    r.stage_answer = f"a{n}"

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(delegate, range(16)))
        top.stage_answer = "done"
    events, says = read_run(live_dir(trace_dir), transcripts_dir(trace_dir), top.trace_id)
    seen = sorted([e.i for e in events] + [s.i for s in says])
    assert seen == list(range(len(seen))) and len(says) == 2 + 32


def test_concurrent_runs_do_not_mix_their_state(tmp_path):
    tracer, emitter, trace_dir = rig(tmp_path)
    ids = []
    lock = threading.Lock()

    def run():
        top, _, _ = conversation(tracer)
        with lock:
            ids.append(top.trace_id)

    threads = [threading.Thread(target=run) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    for trace_id in ids:
        says = read_say(transcripts_dir(trace_dir), trace_id)
        assert [s.kind for s in says] == ["ask", "ask", "answer", "answer"]
    assert emitter.open_runs() == 0 and emitter.remembered_runs() == 0


# --- reading -----------------------------------------------------------------------------------


def test_a_missing_line_cuts_the_run_at_the_first_gap(tmp_path):
    tracer, _, trace_dir = rig(tmp_path)
    top, _, _ = conversation(tracer)
    path = transcripts_dir(trace_dir) / f"{top.trace_id}.say.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    gone = json.loads(lines[1])["i"]  # lose the desk -> finance question
    path.write_text("\n".join([lines[0], *lines[2:]]) + "\n", encoding="utf-8")
    events, says = read_run(live_dir(trace_dir), transcripts_dir(trace_dir), top.trace_id)
    assert all(e.i < gone for e in events) and all(s.i < gone for s in says)
    assert [s.kind for s in says] == ["ask"]  # only the first, in-order, part is shown


def test_a_torn_last_line_and_invalid_lines_are_ignored(tmp_path):
    tracer, _, trace_dir = rig(tmp_path)
    top, _, _ = conversation(tracer)
    path = transcripts_dir(trace_dir) / f"{top.trace_id}.say.jsonl"
    complete = len(read_say(transcripts_dir(trace_dir), top.trace_id))
    good = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({**good, "i": 900, "error": "not allowed"}) + "\n")
        f.write(json.dumps({**good, "i": 901, "speaker": SECRET}) + "\n")
        f.write("not json\n")
        f.write('{"v":1,"i":902,"trace"')  # a write in progress
    assert len(read_say(transcripts_dir(trace_dir), top.trace_id)) == complete


def test_unsafe_or_unknown_trace_ids_read_nothing(tmp_path):
    tracer, _, trace_dir = rig(tmp_path)
    conversation(tracer)
    for bad in ("nope", "../x", "..\\x", "", "a/b", "C:\\Windows", "x" * 500):
        assert read_say(transcripts_dir(trace_dir), bad) == []
        assert read_run(live_dir(trace_dir), transcripts_dir(trace_dir), bad) == ([], [])


def test_a_run_with_no_text_reads_as_events_only(tmp_path):
    tracer, _, trace_dir = rig(tmp_path, text=False)
    top, _, _ = conversation(tracer)
    events, says = read_run(live_dir(trace_dir), transcripts_dir(trace_dir), top.trace_id)
    assert events and says == []


# --- hostile text, names and the real agent ----------------------------------------------------


def test_names_with_planted_text_are_replaced_and_text_is_cleaned(tmp_path):
    tracer, _, trace_dir = rig(tmp_path)
    with tracer.span("request", f"agent {SECRET}", "x", stage_text="hi\x1b[2J there") as top:
        top.stage_answer = "ok"
    [ask, answer] = read_say(transcripts_dir(trace_dir), top.trace_id)
    assert ask.to == "unknown" and "\x1b" not in ask.text
    assert answer.speaker == "unknown"
    assert SECRET not in (live_dir(trace_dir) / f"{top.trace_id}.stage.jsonl").read_text(
        encoding="utf-8"
    )


def test_a_span_stage_text_is_never_written_to_the_trace_line():
    sink = MemorySink()
    tracer = Tracer(sink, prices=PriceTable.load())
    with tracer.span("request", "desk", "x", stage_text=SECRET) as r:
        r.stage_answer = SECRET
    assert SECRET not in sink.events[0].model_dump_json()


def test_the_real_agent_records_the_question_and_the_final_answer(config):  # noqa: F811
    desk = llms([text_response(ANSWER)])
    agent = build_agent(config, llms=desk)
    result = agent.run(QUESTION)
    tdir = transcripts_dir(config.trace.dir)
    says = read_say(tdir, result.trace_id)
    assert [(s.kind, s.speaker, s.to, s.text) for s in says] == [
        ("ask", "you", "desk", QUESTION),
        ("answer", "desk", "you", ANSWER),
    ]


def test_the_real_desk_records_the_forwarded_question_and_the_specialists_answer(config):  # noqa: F811
    forwarded = "Balance for Juniper Cafe in October?"
    desk = llms(
        [
            tool_response(("ask_finance", {"question": forwarded})),
            text_response("Finance says 1,500 ILS."),
        ],
        finance=[text_response("1,500 ILS for invoice 4411.")],
    )
    result = build_agent(config, llms=desk).run(QUESTION)
    says = read_say(transcripts_dir(config.trace.dir), result.trace_id)
    assert [(s.kind, s.speaker, s.to, s.text) for s in says] == [
        ("ask", "you", "desk", QUESTION),
        ("ask", "desk", "finance", forwarded),
        ("answer", "finance", "desk", "1,500 ILS for invoice 4411."),
        ("answer", "desk", "you", "Finance says 1,500 ILS."),
    ]
    assert HAIKU != SONNET  # (the fixture models differ; nothing else depends on it)


def test_a_run_that_stops_records_a_fixed_phrase_not_partial_model_text(config):  # noqa: F811
    cut = ScriptedLLM([text_response("partial text", stop_reason="max_tokens")], model=HAIKU)
    desk = {
        "desk": cut,
        "finance": ScriptedLLM([], model=SONNET),
        "planner": ScriptedLLM([], model=SONNET),
    }
    result = build_agent(config, llms=desk).run(QUESTION)
    says = read_say(transcripts_dir(config.trace.dir), result.trace_id)
    assert says[-1].kind == "answer" and says[-1].text == "stopped: max_tokens"


def test_the_setting_off_means_the_agent_writes_no_transcript(config):  # noqa: F811
    off = config.model_copy(update={"stage": config.stage.model_copy(update={"text": False})})
    result = build_agent(off, llms=llms([text_response("hi")])).run(QUESTION)
    assert not transcripts_dir(config.trace.dir).exists()
    assert (live_dir(config.trace.dir) / f"{result.trace_id}.stage.jsonl").exists()


@pytest.mark.parametrize("text", [True, False])
def test_both_off_means_no_observer_at_all(config, text):  # noqa: F811
    off = config.model_copy(
        update={
            "stage": config.stage.model_copy(update={"text": text}),
            "trace": config.trace.model_copy(update={"live": False}),
        }
    )
    result = build_agent(off, llms=llms([text_response("hi")])).run(QUESTION)
    assert (transcripts_dir(config.trace.dir) / f"{result.trace_id}.say.jsonl").exists() is text
    assert not live_dir(config.trace.dir).exists()
