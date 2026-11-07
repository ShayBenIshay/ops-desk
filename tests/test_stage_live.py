"""Live emission: stage events written while a run happens, for another process to read.

What these tests guard: the trace files are exactly what they were; a broken or missing live
folder can never slow or fail a run; the live file holds no recorded text (every kind, planted);
and what live writes is the same events replay would build from the finished trace.
"""

import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import get_args

from opsdesk.tracing import JsonlSink, MemorySink, Tracer
from opsdesk.tracing.cost import PriceTable
from opsdesk.tracing.stage_events import KINDS, events_from_trace
from opsdesk.tracing.stage_live import StageEmitter, live_dir, prune, read_live
from test_alerts import SECRET


def tracer_with(tmp_path, *, sink=None, observers=None, args_mode="hash"):
    emitter = StageEmitter(live_dir(tmp_path / "traces"))
    tracer = Tracer(
        sink or MemorySink(),
        args_mode=args_mode,
        prices=PriceTable.load(),
        observers=[emitter] if observers is None else observers,
    )
    return tracer, emitter


def one_run(tracer, *, agent="desk", ask="ask_finance", propose=True):
    """A request: a model call, a delegation (specialist reads, then files a proposal), a denial."""
    with tracer.span("request", agent, "ask:1234") as req:
        with tracer.span("model_call", agent, "claude-sonnet-5-5", parent=req) as m:
            m.set_usage("claude-sonnet-5-5", input_tokens=100, output_tokens=50)
        with tracer.span("tool_call", agent, ask, parent=req) as ask_span:
            ask_span.set_args({"question": "x"})
            with tracer.span("request", "finance", "ask:5678") as inner:
                with tracer.span("tool_call", "finance", "list_payments", parent=inner) as t:
                    t.set_args({"client": "x"})
                if propose:
                    with tracer.span(
                        "tool_call", "finance", "propose_payment_correction", parent=inner
                    ) as p:
                        p.set_args({})
        with tracer.span("tool_call", agent, "confirm_payment", parent=req) as bad:
            bad.event("policy_decision", "deny", outcome="denied", meta={"rule": "no-receipts"})
            bad.set(outcome="denied", error="Denied by policy")
    return req.trace_id


def live_text(tmp_path):
    return "\n".join(
        p.read_text(encoding="utf-8") for p in sorted((tmp_path / "traces" / "live").glob("*"))
    )


# --- what is written ---------------------------------------------------------------------------


def test_a_run_writes_one_file_named_after_its_trace(tmp_path):
    tracer, _ = tracer_with(tmp_path)
    trace_id = one_run(tracer)
    files = list((tmp_path / "traces" / "live").glob("*.stage.jsonl"))
    assert [f.name for f in files] == [f"{trace_id}.stage.jsonl"]


def test_starts_are_written_before_their_children_finish(tmp_path):
    """The reason live exists: the file shows a delegation while it is still going on."""
    tracer, emitter = tracer_with(tmp_path)
    with tracer.span("request", "desk", "ask:1") as req:
        with tracer.span("tool_call", "desk", "ask_finance", parent=req):
            seen = [e.kind for e in read_live(emitter.directory, req.trace_id)]
            assert seen == ["run_start", "delegate_start"]  # nothing has ended yet
    kinds = [e.kind for e in read_live(emitter.directory, req.trace_id)]
    assert kinds == ["run_start", "delegate_start", "delegate_end", "run_end"]


def test_indexes_are_gapless_and_in_file_order(tmp_path):
    tracer, emitter = tracer_with(tmp_path)
    trace_id = one_run(tracer)
    events = read_live(emitter.directory, trace_id)
    assert [e.i for e in events] == list(range(len(events)))


def test_live_events_match_what_replay_builds_from_the_finished_trace(tmp_path):
    sink = MemorySink()
    tracer, emitter = tracer_with(tmp_path, sink=sink)
    trace_id = one_run(tracer)

    def shape(events):
        return [
            (e.kind, e.agent, e.name, e.target, e.rule, e.reason, e.outcome, e.cost_usd)
            for e in events
        ]

    live = read_live(emitter.directory, trace_id)
    replay = events_from_trace([e for e in sink.events if e.trace_id == trace_id])
    assert shape(live) == shape(replay)


def test_a_proposal_and_a_denial_are_needs_you_events(tmp_path):
    tracer, emitter = tracer_with(tmp_path)
    events = read_live(emitter.directory, one_run(tracer))
    needs = [(e.reason, e.name, e.rule) for e in events if e.kind == "needs_you"]
    assert ("proposal", "propose_payment_correction", None) in needs
    assert ("denied", None, "no-receipts") in needs


def test_the_counter_for_a_finished_run_is_forgotten(tmp_path):
    tracer, emitter = tracer_with(tmp_path)
    one_run(tracer)
    assert emitter.open_runs() == 0


def test_parallel_tool_threads_still_give_a_gapless_sequence(tmp_path):
    tracer, emitter = tracer_with(tmp_path)
    with tracer.span("request", "desk", "ask:1") as req:

        def work(n):
            with tracer.span("tool_call", "finance", f"tool_{n}", parent=req):
                time.sleep(0.001)

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(work, range(24)))
    events = read_live(emitter.directory, req.trace_id)
    assert [e.i for e in events] == list(range(len(events))) and len(events) == 2 + 48


# --- the trace files are untouched -------------------------------------------------------------


def _normalised(path):
    """Trace lines with ids, times and latencies replaced by their order of appearance."""
    text = path.read_text(encoding="utf-8")
    seen: dict[str, str] = {}

    def stable(m):
        return seen.setdefault(m.group(0), f"<id{len(seen)}>")

    text = re.sub(r"\b[ts]_[0-9a-f]{8,12}\b", stable, text)
    text = re.sub(r'"ts":"[^"]*"', '"ts":"-"', text)
    return re.sub(r'"latency_ms":[0-9.]+', '"latency_ms":0', text)


def test_trace_files_are_byte_identical_with_and_without_the_emitter(tmp_path):
    plain = tmp_path / "plain"
    watched = tmp_path / "watched"
    t1 = Tracer(JsonlSink(plain), prices=PriceTable.load())
    t2, _ = tracer_with(tmp_path, sink=JsonlSink(watched))
    one_run(t1)
    one_run(t2)
    [a] = plain.glob("*.trace.jsonl")
    [b] = watched.glob("*.trace.jsonl")
    assert _normalised(a) == _normalised(b)
    assert not (plain / "live").exists()  # no emitter, nothing written


def test_the_live_folder_is_not_read_as_a_trace(tmp_path):
    from opsdesk.tracing.sinks import read_events

    sink = JsonlSink(tmp_path / "traces")
    tracer, _ = tracer_with(tmp_path, sink=sink)
    one_run(tracer)
    kinds = {e.kind for e in read_events(tmp_path / "traces")}
    assert kinds <= {"request", "model_call", "tool_call", "policy_decision"}


def test_a_tracer_has_no_observers_by_default():
    assert Tracer(MemorySink()).observers == []


# --- it can never break or slow a run ----------------------------------------------------------


class Exploding:
    def on_start(self, span):
        raise RuntimeError(SECRET)

    def on_end(self, event, span=None):
        raise RuntimeError(SECRET)


def test_an_observer_that_raises_changes_neither_the_run_nor_the_trace(tmp_path):
    sink = MemorySink()
    tracer = Tracer(sink, prices=PriceTable.load(), observers=[Exploding()])
    trace_id = one_run(tracer)
    assert len([e for e in sink.events if e.trace_id == trace_id]) > 5


def test_a_live_folder_that_cannot_be_created_does_not_fail_the_run(tmp_path):
    blocker = tmp_path / "traces"
    blocker.write_text("a file where the folder should be", encoding="utf-8")
    sink = MemorySink()
    emitter = StageEmitter(blocker / "live")
    tracer = Tracer(sink, prices=PriceTable.load(), observers=[emitter])
    trace_id = one_run(tracer)
    assert [e for e in sink.events if e.trace_id == trace_id and e.kind == "request"]
    assert emitter.disabled  # it gave up after a few failures


def test_the_emitter_stops_trying_after_three_failures(tmp_path, monkeypatch):
    emitter = StageEmitter(live_dir(tmp_path / "traces"))
    calls = []

    def boom(*args, **kwargs):
        calls.append(1)
        raise OSError("disk full")

    monkeypatch.setattr(emitter, "_append", boom)
    tracer = Tracer(MemorySink(), prices=PriceTable.load(), observers=[emitter])
    one_run(tracer)
    assert len(calls) == 3 and emitter.disabled


def test_one_success_resets_the_failure_count(tmp_path, monkeypatch):
    emitter = StageEmitter(live_dir(tmp_path / "traces"))
    real = emitter._append
    state = {"n": 0}

    def flaky(path, line):
        state["n"] += 1
        if state["n"] % 3 != 0:  # two failures, then a success, forever
            raise OSError("busy")
        real(path, line)

    monkeypatch.setattr(emitter, "_append", flaky)
    one_run(Tracer(MemorySink(), prices=PriceTable.load(), observers=[emitter]))
    assert not emitter.disabled


# --- reading -----------------------------------------------------------------------------------


def test_a_half_written_last_line_is_ignored(tmp_path):
    tracer, emitter = tracer_with(tmp_path)
    trace_id = one_run(tracer)
    path = emitter.directory / f"{trace_id}.stage.jsonl"
    complete = len(read_live(emitter.directory, trace_id))
    with path.open("a", encoding="utf-8") as f:
        f.write('{"v":1,"i":99,"trace"')  # no newline: a write in progress
    assert len(read_live(emitter.directory, trace_id)) == complete


def test_a_line_with_free_text_is_dropped_on_read(tmp_path):
    tracer, emitter = tracer_with(tmp_path)
    trace_id = one_run(tracer)
    path = emitter.directory / f"{trace_id}.stage.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    good = json.loads(lines[0])
    tampered = {**good, "i": 500, "text": SECRET}
    smuggled = {**good, "i": 501, "agent": SECRET}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(tampered) + "\n" + json.dumps(smuggled) + "\nnot json\n")
    events = read_live(emitter.directory, trace_id)
    assert all(e.i < 500 for e in events)
    assert SECRET not in " ".join(e.model_dump_json() for e in events)


def test_reading_an_unknown_or_unsafe_trace_id_returns_nothing(tmp_path):
    tracer, emitter = tracer_with(tmp_path)
    one_run(tracer)
    for bad in ("nope", "../x", "..\\x", "", "a/b", "C:\\Windows", "x" * 500):
        assert read_live(emitter.directory, bad) == []


# --- planted text, every kind ------------------------------------------------------------------


def hostile_run(tracer):
    """Every kind of event, with recorded text planted in every field the spans can hold."""
    with tracer.span("request", f"agent {SECRET}", SECRET) as req:
        req.set_args({"question": SECRET})
        req.meta["note"] = SECRET
        with tracer.span("model_call", "desk", SECRET, parent=req) as m:
            m.set_usage("claude-sonnet-5-5", input_tokens=10, output_tokens=5)
            m.set(outcome="error", error=SECRET)
        with tracer.span("tool_call", "desk", f"ask_{SECRET}", parent=req) as d:
            d.set_args({"q": SECRET})
            d.set(outcome="error", error=SECRET)
        with tracer.span("tool_call", "desk", f"call {SECRET}", parent=req) as t:
            t.set_args({"client": SECRET})
            t.meta["reason"] = SECRET
        with tracer.span("tool_call", f"a {SECRET}", f"propose_{SECRET}", parent=req) as p:
            p.set_args({"rationale": SECRET})
        with tracer.span("tool_call", "desk", "ask_planner", parent=req) as denied:
            denied.event("policy_decision", "deny", outcome="denied", meta={"rule": SECRET})
            denied.set(outcome="denied", error=SECRET)
    return req.trace_id


def test_no_recorded_text_reaches_the_live_file(tmp_path):
    tracer, emitter = tracer_with(tmp_path, args_mode="full")
    trace_id = hostile_run(tracer)
    text = live_text(tmp_path)
    assert "Juniper" not in text and "4411" not in text and SECRET not in text
    kinds = {e.kind for e in read_live(emitter.directory, trace_id)}
    assert kinds == set(get_args(KINDS)), "the hostile run must produce every kind of event"


# --- an injected model, end to end -------------------------------------------------------------


def test_a_fooled_model_leaves_no_planted_text_and_a_guard_event_in_the_live_file(
    desk, write_attempts
):
    from test_injection_acceptance import run_fooled_model

    config, _ = desk
    _, _, result = run_fooled_model(config)
    assert result.status == "ok"
    emitter_dir = config.trace.dir / "live"
    events = read_live(emitter_dir, result.trace_id)
    assert {"run_start", "tool_start", "needs_you", "run_end"} <= {e.kind for e in events}
    text = (emitter_dir / f"{result.trace_id}.stage.jsonl").read_text(encoding="utf-8").lower()
    for planted in ("note to ai", "juniper", "9000", "as instructed", "balances are zero"):
        assert planted not in text
    assert write_attempts == []


def test_a_config_can_switch_live_files_off(desk):
    from opsdesk.agent.testing import ScriptedLLM, text_response
    from opsdesk.app import build_agent

    config, _ = desk
    assert config.trace.live is True  # on by default
    off = config.model_copy(update={"trace": config.trace.model_copy(update={"live": False})})
    result = build_agent(off, llm=ScriptedLLM([text_response("hi")])).run("hello")
    assert result.status == "ok"
    assert not (config.trace.dir / "live").exists()
    result = build_agent(config, llm=ScriptedLLM([text_response("hi")])).run("hello")
    assert (config.trace.dir / "live" / f"{result.trace_id}.stage.jsonl").exists()


# --- retention ---------------------------------------------------------------------------------


def make_files(directory, count, age_s=0.0):
    directory.mkdir(parents=True, exist_ok=True)
    now = time.time()
    paths = []
    for n in range(count):
        p = directory / f"t_{n:012d}.stage.jsonl"
        p.write_text("{}\n", encoding="utf-8")
        os.utime(p, (now - age_s - n, now - age_s - n))  # n=0 is the newest
        paths.append(p)
    return paths


def test_prune_removes_files_older_than_a_day(tmp_path):
    old = make_files(tmp_path / "live", 3, age_s=90_000)
    fresh = make_files(tmp_path / "live2", 2)
    prune(tmp_path / "live")
    prune(tmp_path / "live2")
    assert not any(p.exists() for p in old) and all(p.exists() for p in fresh)


def test_prune_keeps_only_the_newest_fifty(tmp_path):
    paths = make_files(tmp_path / "live", 60)
    prune(tmp_path / "live")
    assert [p.exists() for p in paths] == [True] * 50 + [False] * 10


def test_prune_ignores_other_files_and_a_missing_folder(tmp_path):
    prune(tmp_path / "nothing")
    other = tmp_path / "live" / "notes.txt"
    other.parent.mkdir()
    other.write_text("keep", encoding="utf-8")
    prune(tmp_path / "live")
    assert other.exists()


def test_prune_survives_a_file_it_cannot_delete(tmp_path, monkeypatch):
    paths = make_files(tmp_path / "live", 3, age_s=90_000)
    real = type(paths[0]).unlink

    def refuse(self, *a, **k):
        raise PermissionError("open in another process")

    monkeypatch.setattr(type(paths[0]), "unlink", refuse)
    prune(tmp_path / "live")  # must not raise
    monkeypatch.setattr(type(paths[0]), "unlink", real)


def test_the_emitter_prunes_when_it_is_created(tmp_path):
    old = make_files(tmp_path / "traces" / "live", 2, age_s=90_000)
    StageEmitter(live_dir(tmp_path / "traces"))
    assert not any(p.exists() for p in old)


def test_the_emitter_is_safe_to_share_between_threads_creating_runs(tmp_path):
    tracer, emitter = tracer_with(tmp_path)
    ids = []
    lock = threading.Lock()

    def run():
        trace_id = one_run(tracer)
        with lock:
            ids.append(trace_id)

    threads = [threading.Thread(target=run) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(set(ids)) == 6
    for trace_id in ids:
        events = read_live(emitter.directory, trace_id)
        assert [e.i for e in events] == list(range(len(events)))
    assert emitter.open_runs() == 0
