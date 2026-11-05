import threading
from decimal import Decimal

import pytest

from opsdesk.tracing import JsonlSink, MemorySink, PriceTable, Tracer, read_events


@pytest.fixture()
def sink() -> MemorySink:
    return MemorySink()


@pytest.fixture()
def tracer(sink) -> Tracer:
    return Tracer(sink)


def by_name(sink, name):
    return next(e for e in sink.events if e.name == name)


# --- cost -------------------------------------------------------------------------------------


def test_cost_for_a_known_model_is_exact():
    prices = PriceTable.load()
    # 1,840 in @ $2 + 96 out @ $10 + 1,500 cache-read @ $0.20, per million tokens
    cost = prices.cost("claude-sonnet-5-5", 1840, 96, 1500)
    assert cost == Decimal("0.004940")


def test_one_million_tokens_cost_the_listed_price():
    prices = PriceTable.load()
    assert prices.cost("claude-sonnet-5-5", input_tokens=1_000_000) == Decimal("2.000000")
    assert prices.cost("claude-sonnet-5-5", output_tokens=1_000_000) == Decimal("10.000000")


def test_cache_write_uses_the_multiplier_when_no_explicit_price():
    prices = PriceTable.load()
    assert prices.cost("claude-sonnet-5-5", cache_write_tokens=1_000_000) == Decimal("2.500000")


def test_unknown_model_has_no_cost_rather_than_a_guess():
    assert PriceTable.load().cost("claude-imaginary-9", 1000, 1000) is None


def test_price_file_can_be_overridden(tmp_path):
    f = tmp_path / "prices.yaml"
    f.write_text("models:\n  m: {input: 1, output: 3, cache_read: 0.5}\n", encoding="utf-8")
    prices = PriceTable.load(f)
    assert prices.cost("m", 1_000_000, 1_000_000, 1_000_000) == Decimal("4.500000")


# --- spans ------------------------------------------------------------------------------------


def test_nested_spans_link_parent_and_share_a_trace(tracer, sink):
    with tracer.span("request", "main", "ask"):
        with tracer.span("model_call", "main", "m"):
            pass
        with tracer.span("tool_call", "main", "list_clients"):
            pass
    request, model, tool = by_name(sink, "ask"), by_name(sink, "m"), by_name(sink, "list_clients")
    assert request.parent_span_id is None
    assert model.parent_span_id == tool.parent_span_id == request.span_id
    assert {request.trace_id, model.trace_id, tool.trace_id} == {request.trace_id}


def test_children_are_written_before_their_parent_but_seq_records_start_order(tracer, sink):
    with tracer.span("request", "main", "ask"):
        with tracer.span("model_call", "main", "m"):
            pass
    assert [e.name for e in sink.events] == ["m", "ask"]  # end order
    assert by_name(sink, "ask").seq < by_name(sink, "m").seq  # start order


def test_separate_requests_get_separate_trace_ids(tracer, sink):
    with tracer.span("request", "main", "one"):
        pass
    with tracer.span("request", "main", "two"):
        pass
    assert by_name(sink, "one").trace_id != by_name(sink, "two").trace_id


def test_explicit_parent_works_across_threads(tracer, sink):
    with tracer.span("request", "main", "ask") as request:

        def work():
            with tracer.span("tool_call", "main", "in-thread", parent=request):
                pass

        t = threading.Thread(target=work)
        t.start()
        t.join()
    assert by_name(sink, "in-thread").parent_span_id == request.span_id


def test_default_outcome_is_ok_and_latency_is_recorded(tracer, sink):
    with tracer.span("tool_call", "main", "t"):
        pass
    e = by_name(sink, "t")
    assert e.outcome == "ok" and e.latency_ms is not None and e.latency_ms >= 0


def test_exception_is_recorded_and_still_propagates(tracer, sink):
    with pytest.raises(RuntimeError, match="boom"):
        with tracer.span("tool_call", "main", "t"):
            raise RuntimeError("boom")
    e = by_name(sink, "t")
    assert e.outcome == "error" and e.error == "RuntimeError: boom"


def test_explicit_outcome_is_not_overwritten(tracer, sink):
    with tracer.span("tool_call", "main", "t") as span:
        span.set(outcome="denied", error="not allowed")
    assert by_name(sink, "t").outcome == "denied"


def test_usage_sets_tokens_and_cost(tracer, sink):
    with tracer.span("model_call", "main", "claude-sonnet-5-5") as span:
        span.set_usage(
            "claude-sonnet-5-5", input_tokens=1840, output_tokens=96, cache_read_tokens=1500
        )
    e = by_name(sink, "claude-sonnet-5-5")
    assert (e.input_tokens, e.output_tokens, e.cache_read_tokens) == (1840, 96, 1500)
    assert e.cost_usd == Decimal("0.004940")


def test_unpriced_model_records_tokens_and_explains_the_missing_cost(tracer, sink):
    with tracer.span("model_call", "main", "mystery") as span:
        span.set_usage("mystery", input_tokens=10, output_tokens=5)
    e = by_name(sink, "mystery")
    assert e.cost_usd is None and "no price configured" in e.meta["cost"]


def test_instant_event_is_a_child_with_zero_latency(tracer, sink):
    with tracer.span("tool_call", "main", "t") as span:
        span.event("policy_decision", "allow", meta={"rule": "allow-all"})
    decision = by_name(sink, "allow")
    assert decision.parent_span_id == by_name(sink, "t").span_id
    assert decision.latency_ms == 0.0 and decision.meta == {"rule": "allow-all"}


# --- argument privacy -------------------------------------------------------------------------


def test_args_mode_hash_is_the_default_and_stores_no_values(sink):
    tracer = Tracer(sink)
    with tracer.span("tool_call", "main", "t") as span:
        span.set_args({"client": "brightside-bakery"})
    e = by_name(sink, "t")
    assert e.args is None and len(e.args_hash) == 16


def test_args_mode_full_stores_the_arguments(sink):
    tracer = Tracer(sink, args_mode="full")
    with tracer.span("tool_call", "main", "t") as span:
        span.set_args({"client": "brightside-bakery"})
    assert by_name(sink, "t").args == {"client": "brightside-bakery"}


def test_args_mode_none_stores_nothing(sink):
    tracer = Tracer(sink, args_mode="none")
    with tracer.span("tool_call", "main", "t") as span:
        span.set_args({"client": "x"})
    e = by_name(sink, "t")
    assert e.args is None and e.args_hash is None


def test_args_hash_ignores_key_order_but_not_values(sink):
    tracer = Tracer(sink)
    for name, args in [("a", {"x": 1, "y": 2}), ("b", {"y": 2, "x": 1}), ("c", {"x": 1, "y": 3})]:
        with tracer.span("tool_call", "main", name) as span:
            span.set_args(args)
    assert by_name(sink, "a").args_hash == by_name(sink, "b").args_hash
    assert by_name(sink, "a").args_hash != by_name(sink, "c").args_hash


# --- resilience and storage -------------------------------------------------------------------


def test_a_failing_sink_never_breaks_the_request():
    class Broken:
        def write(self, event):
            raise OSError("disk full")

    tracer = Tracer(Broken())
    with tracer.span("request", "main", "ask"):
        result = 42
    assert result == 42


def test_jsonl_roundtrip_and_trace_filter(tmp_path):
    tracer = Tracer(JsonlSink(tmp_path))
    with tracer.span("request", "main", "first") as first:
        with tracer.span("model_call", "main", "claude-sonnet-5-5") as call:
            call.set_usage("claude-sonnet-5-5", input_tokens=100, output_tokens=10)
    with tracer.span("request", "main", "second"):
        pass
    files = list(tmp_path.glob("*.trace.jsonl"))
    assert len(files) == 1
    everything = read_events(tmp_path)
    assert len(everything) == 3
    only_first = read_events(tmp_path, trace_id=first.trace_id)
    assert {e.name for e in only_first} == {"first", "claude-sonnet-5-5"}
    assert next(e for e in only_first if e.kind == "model_call").cost_usd == Decimal("0.000300")


def test_torn_lines_are_skipped_when_reading(tmp_path):
    tracer = Tracer(JsonlSink(tmp_path))
    with tracer.span("request", "main", "ok"):
        pass
    path = next(tmp_path.glob("*.trace.jsonl"))
    with path.open("a", encoding="utf-8") as f:
        f.write('{"trace_id": "t_x", "span_id"\n')  # half-written line
    assert [e.name for e in read_events(tmp_path)] == ["ok"]


def test_concurrent_writers_produce_only_whole_lines(tmp_path):
    tracer = Tracer(JsonlSink(tmp_path))

    def work(i):
        for _ in range(20):
            with tracer.span("tool_call", "main", f"t{i}"):
                pass

    threads = [threading.Thread(target=work, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(read_events(tmp_path)) == 200
