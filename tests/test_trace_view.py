from decimal import Decimal

import pytest

from opsdesk import cli
from opsdesk.config import load_config
from opsdesk.tracing import JsonlSink, MemorySink, Tracer, read_events
from opsdesk.tracing.view import list_traces, render_tree, resolve_trace_id, summarize

MODEL = "claude-sonnet-5-5"


def record_request(tracer: Tracer, label: str = "what is open?") -> None:
    """A typical request: model asks for two tools, then answers."""
    with tracer.span("request", "main", label):
        with tracer.span("model_call", "main", MODEL) as call:
            call.set_usage(MODEL, input_tokens=1000, output_tokens=100, cache_read_tokens=500)
        with tracer.span("tool_call", "main", "list_tasks") as tool:
            tool.set_args({"owner": "x"})
            tool.event("policy_decision", "allow", meta={"rule": "allow-all"})
        with tracer.span("tool_call", "main", "compute_balance") as tool:
            tool.set(outcome="error", error="harbor-legal: cannot combine ILS with USD")
        with tracer.span("model_call", "main", MODEL) as call:
            call.set_usage(MODEL, input_tokens=1200, output_tokens=200, cache_read_tokens=500)


@pytest.fixture()
def events():
    sink = MemorySink()
    record_request(Tracer(sink))
    return sink.events


def test_summary_totals_come_from_model_calls_only(events):
    s = summarize(events)
    assert (s.model_calls, s.tool_calls) == (2, 2)
    assert s.input_tokens == 1000 + 500 + 1200 + 500  # uncached + cache-read, both calls
    assert s.output_tokens == 300
    assert s.name == "what is open?" and s.outcome == "ok"


def test_summary_cost_is_the_sum_of_the_calls(events):
    calls = [e for e in events if e.kind == "model_call"]
    assert summarize(events).cost_usd == sum(c.cost_usd for c in calls)
    # first call: 1000*2 + 100*10 + 500*0.20 = 3100 -> $0.0031
    assert calls[0].cost_usd == Decimal("0.003100")


def test_tree_shows_nesting_in_start_order(events):
    lines = render_tree(events).splitlines()
    assert lines[0].startswith("request what is open?")
    kinds = [ln.lstrip("|`- ").split()[0] for ln in lines[1:5]]
    assert kinds == ["model_call", "tool_call", "policy_decision", "tool_call"]
    # the policy decision is indented under its tool call
    assert any(ln.startswith("|   `-- policy_decision allow") for ln in lines)


def test_cache_writes_are_shown_because_they_explain_the_cost():
    sink = MemorySink()
    with Tracer(sink).span("model_call", "main", MODEL) as call:
        call.set_usage(MODEL, input_tokens=4, output_tokens=127, cache_write_tokens=2330)
    line = render_tree(sink.events).splitlines()[0]
    assert "in 4 + 2,330 written out 127" in line and "$0.0071" in line


def test_tree_flags_failures_with_their_reason(events):
    tree = render_tree(events)
    assert "compute_balance [error]" in tree
    assert "cannot combine ILS with USD" in tree


def test_tree_footer_has_totals(events):
    footer = render_tree(events).splitlines()[-1]
    assert footer.startswith("total: 2 model calls, 2 tool calls")
    assert "$0." in footer


def test_tree_is_pure_ascii_so_any_console_can_print_it(events):
    render_tree(events).encode("ascii")


def test_orphaned_events_are_still_shown(events):
    orphans = [e for e in events if e.kind != "request"]  # parent line lost
    assert "model_call" in render_tree(orphans)


def test_list_traces_is_newest_first_and_limited():
    sink = MemorySink()
    tracer = Tracer(sink)
    for label in ("one", "two", "three"):
        record_request(tracer, label)
    listing = list_traces(sink.events, limit=2)
    assert [s.name for s in listing] == ["three", "two"]


def test_prefix_resolution(events):
    trace_id = events[0].trace_id
    assert resolve_trace_id(events, trace_id[:6]) == trace_id
    with pytest.raises(LookupError, match="no trace"):
        resolve_trace_id(events, "t_zzzz")


def test_ambiguous_prefix_is_an_error():
    sink = MemorySink()
    tracer = Tracer(sink)
    record_request(tracer)
    record_request(tracer)
    with pytest.raises(LookupError, match="ambiguous"):
        resolve_trace_id(sink.events, "t_")


# --- CLI --------------------------------------------------------------------------------------


@pytest.fixture()
def trace_dir(tmp_path):
    record_request(Tracer(JsonlSink(tmp_path)))
    return tmp_path


def test_cli_list(trace_dir, capsys):
    assert cli.main(["trace", "list", "--dir", str(trace_dir)]) == 0
    out = capsys.readouterr().out
    assert "what is open?" in out and "2 model / 2 tool" in out


def test_cli_show_accepts_a_prefix(trace_dir, capsys):
    trace_id = read_events(trace_dir)[0].trace_id
    assert cli.main(["trace", "show", trace_id[:5], "--dir", str(trace_dir)]) == 0
    assert "compute_balance [error]" in capsys.readouterr().out


def test_cli_show_unknown_trace_fails_cleanly(trace_dir, capsys):
    assert cli.main(["trace", "show", "t_nope", "--dir", str(trace_dir)]) == 1
    assert "no trace matches" in capsys.readouterr().err


def test_cli_list_with_no_traces(tmp_path, capsys):
    assert cli.main(["trace", "list", "--dir", str(tmp_path)]) == 0
    assert "no traces found" in capsys.readouterr().out


def test_cli_uses_the_trace_dir_from_a_config(acme_config, trace_dir, capsys, tmp_path):
    config = tmp_path / "cfg.yaml"
    config.write_text(
        f"data_dir: {acme_config.data_dir.as_posix()}\n"
        "self_entity: {slug: acme-internal, profile: acme-internal.md}\n"
        f"trace: {{dir: {trace_dir.as_posix()}, args: full}}\n",
        encoding="utf-8",
    )
    assert load_config(config).trace.args == "full"
    assert cli.main(["trace", "list", "--config", str(config)]) == 0
    assert "what is open?" in capsys.readouterr().out


def test_relative_trace_dir_resolves_next_to_the_config(acme_config):
    assert acme_config.trace.dir.name == "traces"
    assert acme_config.trace.dir.parent.name == "acme-agency"
    assert acme_config.trace.args == "hash"


def test_tool_arguments_are_shown_only_when_the_trace_recorded_them():
    from opsdesk.tracing import MemorySink, Tracer
    from opsdesk.tracing.view import render_tree

    for mode, shown in (("full", True), ("hash", False)):
        sink = MemorySink()
        tracer = Tracer(sink, args_mode=mode)
        with tracer.span("request", "desk", "ask") as req:
            with tracer.span("tool_call", "planner", "list_tasks", parent=req) as call:
                call.set_args({"owner": "some-client"})
        assert ('args={"owner": "some-client"}' in render_tree(sink.events)) is shown
