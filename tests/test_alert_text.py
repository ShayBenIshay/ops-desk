"""Telegram with text: a question snippet on request alerts, and a "proposal filed" alert.

What these tests guard: without a context (the dashboard, or `stage.text` off) alerts are exactly
what they were; with one, the detail comes only from the transcript (the question) and the proposal
store, never from an error string, tool arguments or a tool result; alerts are still sent once.
"""

from datetime import date
from decimal import Decimal

import pytest

from opsdesk.alerts import Alert, AlertContext, AlertsConfig, evaluate
from opsdesk.config import load_config
from opsdesk.notify import SendResult, build_context, format_messages, send_new
from opsdesk.proposals import Proposal
from opsdesk.tracing.stage_text import Say
from test_alerts import SECRET, denial, ev, model_call, request, tool_call
from test_notify import FakeNotifier
from test_web import write_config

QUESTION = "What does Juniper Cafe owe us for October?"


def says_for(trace="t1", span="t1-req", text=QUESTION):
    ask = Say.make(
        0,
        "ask",
        trace=trace,
        span=span,
        ts="2026-11-06T10:00:00.000Z",
        speaker="you",
        to="desk",
        text=text,
    )
    return {trace: [ask]}


def context(**kw):
    return AlertContext(says=kw.get("says", says_for()), proposals=kw.get("proposals", []))


def quiet(**kw) -> AlertsConfig:
    base = {
        "max_request_cost_usd": None,
        "max_daily_cost_usd": None,
        "max_request_latency_s": None,
        "on_errors": False,
        "on_denials": False,
        "on_proposals": False,
    }
    return AlertsConfig(**{**base, **kw})


def tool(n=3, name="list_payments", **kw):
    """A tool call with a name of our choosing (the shared helper fixes the name)."""
    return ev(
        span=f"t1-t{n}",
        seq=n,
        kind="tool_call",
        parent_span_id="t1-req",
        name=name,
        **kw,
    )


def propose(n=5, name="propose_payment_correction", **kw):
    return tool(n=n, name=name, agent="finance", **kw)


def proposal(id="p_abc123", tool="propose_payment_correction", file="payments.yaml", **kw):
    fields = {
        "rationale": "Reverse the double entry for Juniper Cafe invoice 4411",
        "diff": "",
        "rules_checked": [],
        "created": "2026-11-06T10:00:00+00:00",
    }
    fields.update(kw)
    return Proposal(id=id, tool=tool, file=file, **fields)


# --- without a context nothing changes ---------------------------------------------------------


def test_without_a_context_no_alert_has_any_detail():
    events = [request(latency_ms=200_000.0), model_call(cost="0.90", outcome="error"), propose()]
    alerts = evaluate(events, AlertsConfig())
    assert alerts and all(a.detail == "" for a in alerts)
    assert not [a for a in alerts if a.kind == "proposal"]  # no proposal alerts either


# --- the question snippet ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("config", "events", "kind"),
    [
        (
            quiet(max_request_cost_usd=Decimal("0.05")),
            [request(), model_call(cost="0.10")],
            "request-cost",
        ),
        (quiet(on_errors=True), [request(), model_call(outcome="error")], "error"),
        (quiet(max_request_latency_s=1), [request(latency_ms=5000.0)], "latency"),
        (
            quiet(on_denials=True),
            [request(), tool_call(n=3, outcome="denied"), denial(n=4)],
            "denial",
        ),
    ],
)
def test_request_alerts_carry_the_question(config, events, kind):
    [alert] = [a for a in evaluate(events, config, context=context()) if a.kind == kind]
    assert alert.detail.splitlines()[0] == f'Q: "{QUESTION}"'


def test_a_long_question_is_cut_for_the_phone():
    long = "word " * 100
    [alert] = evaluate(
        [request(), model_call(outcome="error")],
        quiet(on_errors=True),
        context=context(says=says_for(text=long)),
    )
    q = alert.detail.splitlines()[0]
    assert len(q) <= 110 and q.endswith('…"')


def test_a_denial_names_the_tool_that_was_refused():
    events = [request(), tool(n=3, name="confirm_payment", outcome="denied"), denial(n=4)]
    [alert] = evaluate(events, quiet(on_denials=True), context=context())
    assert "tools: confirm_payment" in alert.detail


def test_a_hostile_tool_name_in_a_denial_is_replaced():
    events = [request(), tool(n=3, name=f"x {SECRET}", outcome="denied"), denial(n=4)]
    [alert] = evaluate(events, quiet(on_denials=True), context=context())
    assert SECRET not in alert.detail and "unknown_tool" in alert.detail


def test_an_alert_for_a_run_with_no_transcript_has_no_detail():
    [alert] = evaluate(
        [request(), model_call(outcome="error")],
        quiet(on_errors=True),
        context=context(says={}),
    )
    assert alert.detail == ""


def test_a_nested_runs_question_is_not_used_for_the_top_level_alert():
    nested = Say.make(
        1,
        "ask",
        trace="t1",
        span="t1-other",
        ts="2026-11-06T10:00:00.000Z",
        speaker="desk",
        to="finance",
        text="forwarded question",
    )
    ctx = AlertContext(says={"t1": [nested]}, proposals=[])
    [alert] = evaluate([request(), model_call(outcome="error")], quiet(on_errors=True), context=ctx)
    assert alert.detail == ""


def test_only_the_transcript_feeds_the_detail_never_errors_arguments_or_meta():
    events = [
        request(name=SECRET, args={"question": SECRET}, error=SECRET),
        model_call(outcome="error", error=SECRET),
        tool_call(
            n=3, outcome="denied", args={"client": SECRET}, error=SECRET, meta={"note": SECRET}
        ),
        denial(n=4, rule="no-agent-receipts"),
        propose(n=5, args={"x": SECRET}, meta={"y": SECRET}),
    ]
    alerts = evaluate(events, AlertsConfig(max_request_cost_usd=Decimal("0.01")), context=context())
    blob = "\n".join(a.message + "\n" + a.detail for a in alerts)
    assert SECRET not in blob and "Juniper" in blob  # the question is in; nothing else is


# --- proposal alerts ---------------------------------------------------------------------------


def test_a_filed_proposal_makes_an_alert_naming_the_proposal():
    events = [request(), propose(n=5)]
    alerts = evaluate(events, quiet(on_proposals=True), context=context(proposals=[proposal()]))
    [alert] = [a for a in alerts if a.kind == "proposal"]
    assert alert.agent == "finance" and "propose_payment_correction" in alert.message
    lines = alert.detail.splitlines()
    assert lines[0] == f'Q: "{QUESTION}"'
    assert "p_abc123 payments.yaml" in lines[1] and "Juniper Cafe invoice 4411" in lines[1]
    assert "opsdesk proposals show p_abc123" in lines[2]
    assert alert.key == "proposal:t1:t1-t5"


def test_a_refused_proposal_makes_no_proposal_alert():
    events = [request(), propose(n=5, outcome="error")]
    alerts = evaluate(events, quiet(on_proposals=True), context=context(proposals=[proposal()]))
    assert alerts == []


def test_the_proposal_is_matched_by_tool_and_time():
    other_tool = proposal(id="p_other", tool="propose_task_update", file="tasks.yaml")
    far_away = proposal(id="p_late", created="2026-11-06T18:00:00+00:00")
    mine = proposal(id="p_mine")
    alerts = evaluate(
        [request(), propose(n=5)],
        quiet(on_proposals=True),
        context=context(proposals=[other_tool, far_away, mine]),
    )
    [alert] = [a for a in alerts if a.kind == "proposal"]
    assert (
        "p_mine" in alert.detail and "p_other" not in alert.detail and "p_late" not in alert.detail
    )


def test_two_proposals_in_one_request_each_get_their_own():
    first = proposal(id="p_one", created="2026-11-06T10:00:00+00:00")
    second = proposal(id="p_two", created="2026-11-06T10:00:00+00:00", file="payments.yaml")
    events = [request(), propose(n=5), propose(n=6)]
    alerts = evaluate(events, quiet(on_proposals=True), context=context(proposals=[first, second]))
    details = sorted(a.detail for a in alerts if a.kind == "proposal")
    assert any("p_one" in d for d in details) and any("p_two" in d for d in details)


def test_a_proposal_with_no_matching_record_still_alerts_without_file_details():
    alerts = evaluate([request(), propose()], quiet(on_proposals=True), context=context())
    [alert] = [a for a in alerts if a.kind == "proposal"]
    assert alert.detail.splitlines() == [f'Q: "{QUESTION}"', "review: opsdesk proposals list"]


def test_the_proposal_alert_can_be_switched_off():
    alerts = evaluate(
        [request(), propose()], quiet(on_proposals=False), context=context(proposals=[proposal()])
    )
    assert alerts == []


def test_a_long_rationale_is_cut():
    long = proposal(rationale="reason " * 100)
    [alert] = [
        a
        for a in evaluate(
            [request(), propose()], quiet(on_proposals=True), context=context(proposals=[long])
        )
        if a.kind == "proposal"
    ]
    assert all(len(line) <= 260 for line in alert.detail.splitlines())


# --- the message -------------------------------------------------------------------------------


def alert_with_detail(n=1, detail='Q: "hello"\nline two'):
    return Alert(
        key=f"k{n}",
        kind="error",
        ts="2026-11-06T10:00:00.000Z",
        agent="desk",
        trace_id=f"t{n}aaaaaaaaaa",
        message="request ended in error",
        detail=detail,
    )


def test_the_detail_is_printed_under_its_alert():
    [message] = format_messages([alert_with_detail()])
    lines = message.splitlines()
    assert 'Q: "hello"' in lines[2] and lines[2].startswith("    ")
    assert lines[3].strip() == "line two"


def test_an_alert_without_detail_prints_as_before():
    [message] = format_messages([alert_with_detail(detail="")])
    assert len(message.splitlines()) == 2


def test_long_lists_with_detail_still_split_under_the_limit():
    alerts = [alert_with_detail(n, detail="Q: " + "x" * 280) for n in range(60)]
    messages = format_messages(alerts, limit=1000)
    assert len(messages) > 1 and all(len(m) <= 1000 for m in messages)


def test_a_detail_line_is_cut_at_300_characters():
    [message] = format_messages([alert_with_detail(detail="y" * 900)])
    assert max(len(line) for line in message.splitlines()) <= 310


def test_sending_includes_the_detail_and_each_alert_is_sent_once(tmp_path):
    state = tmp_path / "sent.json"
    alerts = evaluate(
        [request(), model_call(outcome="error")], quiet(on_errors=True), context=context()
    )
    notifier = FakeNotifier()
    result = send_new(alerts, notifier, state, date(2026, 11, 6))
    assert isinstance(result, SendResult) and len(result.sent) == 1
    assert "Juniper Cafe" in notifier.sent[0]
    again = send_new(alerts, notifier, state, date(2026, 11, 6))
    assert again.sent == [] and len(notifier.sent) == 1


# --- building the context ----------------------------------------------------------------------


def test_with_the_text_switch_off_there_is_no_context(tmp_path):
    config = load_config(write_config(tmp_path, "stage: {text: false}\n"))
    assert build_context(config, [request()]) is None


def test_with_the_text_switch_on_the_context_reads_the_transcripts_and_proposals(tmp_path):
    from opsdesk.proposals import ProposalStore
    from opsdesk.tracing import JsonlSink, Tracer
    from opsdesk.tracing.cost import PriceTable
    from opsdesk.tracing.sinks import read_events
    from opsdesk.tracing.stage_live import StageEmitter, transcripts_dir

    config = load_config(write_config(tmp_path))
    tracer = Tracer(
        JsonlSink(config.trace.dir),
        prices=PriceTable.load(),
        observers=[StageEmitter(None, text_directory=transcripts_dir(config.trace.dir))],
    )
    with tracer.span("request", "desk", "x", stage_text=QUESTION) as top:
        top.stage_answer = "ok"
    ProposalStore(config.proposals_dir).save(proposal())
    ctx = build_context(config, read_events(config.trace.dir))
    assert ctx is not None
    assert [s.text for s in ctx.says[top.trace_id]][0] == QUESTION
    assert [p.id for p in ctx.proposals] == ["p_abc123"]


def test_a_damaged_proposal_store_does_not_stop_the_alerts(tmp_path):
    config = load_config(write_config(tmp_path))
    config.proposals_dir.mkdir(parents=True)
    (config.proposals_dir / "broken.json").write_text("{not json", encoding="utf-8")
    ctx = build_context(config, [request()])
    assert ctx is not None and ctx.proposals == []


def test_an_event_helper_is_importable():
    assert ev("t1").trace_id == "t1"
