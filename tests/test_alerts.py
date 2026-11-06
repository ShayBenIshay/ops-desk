"""Alert rules: pure functions from trace events and thresholds to alerts. Nothing is sent here."""

from decimal import Decimal

import pytest

from opsdesk.alerts import AlertsConfig, evaluate
from opsdesk.config import load_config
from opsdesk.timeutil import zone
from opsdesk.tracing.events import TraceEvent

DAY = "2026-11-06"
SECRET = "Juniper Cafe invoice 4411"  # stands in for a question or an error that names real data


def ev(trace="t1", span="s1", seq=1, kind="request", **kw) -> TraceEvent:
    fields = {
        "trace_id": trace,
        "span_id": span,
        "seq": seq,
        "ts": f"{DAY}T10:00:00.000Z",
        "kind": kind,
        "agent": "desk",
        "name": "ask",
        "outcome": "ok",
        "latency_ms": 1000.0,
    }
    fields.update(kw)
    return TraceEvent(**fields)


def request(trace="t1", **kw) -> TraceEvent:
    return ev(trace=trace, span=f"{trace}-req", seq=1, kind="request", **kw)


def model_call(trace="t1", n=2, cost="0.10", **kw) -> TraceEvent:
    fields = {"name": "claude-sonnet-5-5", "cost_usd": Decimal(cost), **kw}
    return ev(
        trace=trace,
        span=f"{trace}-m{n}",
        seq=n,
        kind="model_call",
        parent_span_id=f"{trace}-req",
        **fields,
    )


def tool_call(trace="t1", n=3, **kw) -> TraceEvent:
    return ev(
        trace=trace,
        span=f"{trace}-t{n}",
        seq=n,
        kind="tool_call",
        parent_span_id=f"{trace}-req",
        name="list_payments",
        **kw,
    )


def denial(trace="t1", n=4, rule="no-agent-receipts", parent=None, **kw) -> TraceEvent:
    fields = {
        "outcome": "denied",
        "latency_ms": 0.0,
        "meta": {"rule": rule, "reason": SECRET},
        **kw,
    }
    return ev(
        trace=trace,
        span=f"{trace}-d{n}",
        seq=n,
        kind="policy_decision",
        parent_span_id=parent or f"{trace}-t3",
        name="deny",
        **fields,
    )


def only(alerts, kind):
    return [a for a in alerts if a.kind == kind]


def quiet(**kw) -> AlertsConfig:
    """Every rule off unless the test turns it on."""
    base = {
        "max_request_cost_usd": None,
        "max_daily_cost_usd": None,
        "max_request_latency_s": None,
        "on_errors": False,
        "on_denials": False,
    }
    base.update(kw)
    return AlertsConfig(**base)


# --- request cost ------------------------------------------------------------------------------


def test_request_over_the_cost_limit_alerts():
    events = [request(), model_call(n=2, cost="0.20"), model_call(n=3, cost="0.15")]
    alerts = evaluate(events, quiet(max_request_cost_usd=Decimal("0.30")))
    assert [a.kind for a in alerts] == ["request-cost"]
    assert alerts[0].trace_id == "t1"
    assert "0.35" in alerts[0].message and "0.30" in alerts[0].message


def test_request_exactly_at_the_limit_does_not_alert():
    events = [request(), model_call(cost="0.30")]
    assert evaluate(events, quiet(max_request_cost_usd=Decimal("0.30"))) == []


def test_request_cost_counts_model_calls_only_and_skips_unpriced_ones():
    events = [request(), model_call(n=2, cost="0.10"), model_call(n=3, cost="0.10")]
    events.append(model_call(n=4, cost="0.10").model_copy(update={"cost_usd": None}))
    assert evaluate(events, quiet(max_request_cost_usd=Decimal("0.25"))) == []


# --- daily cost --------------------------------------------------------------------------------


def test_daily_total_across_requests_alerts_once_for_the_day():
    events = [
        request("a"), model_call("a", cost="0.60"),
        request("b"), model_call("b", cost="0.60"),
    ]  # fmt: skip
    alerts = evaluate(events, quiet(max_daily_cost_usd=Decimal("1.00")))
    assert [a.kind for a in alerts] == ["daily-cost"]
    assert alerts[0].key == f"daily-cost:{DAY}"
    assert alerts[0].trace_id is None
    assert "1.20" in alerts[0].message


def test_days_are_not_added_together():
    next_day = {"ts": "2026-11-07T10:00:00.000Z"}
    events = [
        request("a"), model_call("a", cost="0.60"),
        request("b", **next_day), model_call("b", cost="0.60", **next_day),
    ]  # fmt: skip
    assert evaluate(events, quiet(max_daily_cost_usd=Decimal("1.00"))) == []


# --- errors ------------------------------------------------------------------------------------


def test_a_failed_model_call_alerts():
    events = [request(outcome="error"), model_call(outcome="error", error=SECRET)]
    alerts = only(evaluate(events, quiet(on_errors=True)), "error")
    assert len(alerts) == 1  # one alert per trace, not one per failing span
    assert alerts[0].key == "error:t1"


def test_a_timeout_alerts():
    events = [request(outcome="timeout")]
    assert [a.kind for a in evaluate(events, quiet(on_errors=True))] == ["error"]


def test_a_tool_returning_an_error_is_normal_and_does_not_alert():
    events = [request(), model_call(), tool_call(outcome="error", error=SECRET)]
    assert evaluate(events, quiet(on_errors=True)) == []


# --- denials -----------------------------------------------------------------------------------


def test_denials_alert_once_per_trace_and_name_the_rules():
    events = [
        request(), tool_call(outcome="denied"),
        denial(n=4, rule="no-agent-receipts"), denial(n=5, rule="deny-by-default"),
    ]  # fmt: skip
    alerts = only(evaluate(events, quiet(on_denials=True)), "denial")
    assert len(alerts) == 1
    assert "2 " in alerts[0].message
    assert "no-agent-receipts" in alerts[0].message and "deny-by-default" in alerts[0].message


def test_an_allowed_policy_decision_is_not_a_denial():
    allow = denial().model_copy(update={"name": "allow", "outcome": "ok"})
    assert evaluate([request(), tool_call(), allow], quiet(on_denials=True)) == []


# --- latency -----------------------------------------------------------------------------------


def test_slow_top_level_request_alerts():
    alerts = evaluate([request(latency_ms=95_000.0)], quiet(max_request_latency_s=60))
    assert [a.kind for a in alerts] == ["latency"]
    assert "95" in alerts[0].message and "60" in alerts[0].message


def test_a_slow_nested_specialist_request_alone_does_not_alert():
    nested = ev(span="t1-nested", seq=5, parent_span_id="t1-t3", latency_ms=95_000.0)
    assert evaluate([request(), nested], quiet(max_request_latency_s=60)) == []


# --- switches, defaults, privacy ---------------------------------------------------------------


def test_a_rule_set_to_none_or_false_is_off():
    events = [
        request(latency_ms=999_000.0, outcome="error"), model_call(cost="99"), denial(),
    ]  # fmt: skip
    assert evaluate(events, quiet()) == []


def test_defaults_are_on_and_a_calm_request_stays_quiet():
    assert evaluate([request(), model_call(cost="0.02"), tool_call()], AlertsConfig()) == []
    assert AlertsConfig().on_errors and AlertsConfig().on_denials


def test_alert_text_never_contains_names_questions_or_error_text():
    events = [
        request(name=f"ask {SECRET}", outcome="error", latency_ms=999_000.0),
        model_call(cost="9", outcome="error", error=SECRET),
        tool_call(outcome="denied", error=SECRET),
        denial(rule="no-agent-receipts"),
    ]
    cfg = AlertsConfig(max_request_cost_usd=Decimal("1"), max_request_latency_s=60)
    alerts = evaluate(events, cfg)
    kinds = {"request-cost", "daily-cost", "error", "denial", "latency"}
    assert {a.kind for a in alerts} == kinds
    for a in alerts:
        text = " ".join([a.key, a.kind, a.agent, a.message])
        assert "Juniper" not in text and "4411" not in text and "ask " not in text


def test_the_same_events_give_the_same_alerts_in_the_same_order():
    events = [request(outcome="error"), model_call(cost="9"), denial()]
    cfg = AlertsConfig(max_request_cost_usd=Decimal("1"))
    assert evaluate(events, cfg) == evaluate(list(reversed(events)), cfg)


def test_alert_keys_are_unique_so_dedup_can_use_them():
    events = [request(), model_call(cost="9"), denial(n=4), denial(n=5)]
    alerts = evaluate(events, AlertsConfig(max_request_cost_usd=Decimal("1")))
    assert len({a.key for a in alerts}) == len(alerts)


# --- config ------------------------------------------------------------------------------------


def test_alerts_section_loads_from_the_config(tmp_path):
    (tmp_path / "data").mkdir()
    cfg = tmp_path / "c.yaml"
    cfg.write_text(
        "data_dir: data\n"
        "self_entity: {slug: acme, profile: acme.md}\n"
        "alerts:\n  max_request_cost_usd: 0.4\n  max_daily_cost_usd: null\n  on_denials: false\n",
        encoding="utf-8",
    )
    alerts = load_config(cfg).alerts
    assert alerts.max_request_cost_usd == Decimal("0.4")
    assert alerts.max_daily_cost_usd is None
    assert alerts.on_denials is False and alerts.on_errors is True


def test_unknown_alert_setting_is_refused_by_name():
    with pytest.raises(ValueError, match="max_request_cost"):
        AlertsConfig(max_request_cost=1)


# --- the command -------------------------------------------------------------------------------


def _deployment(tmp_path, events, extra=""):
    from opsdesk.cli import main
    from opsdesk.tracing import JsonlSink

    (tmp_path / "data").mkdir()
    cfg = tmp_path / "c.yaml"
    cfg.write_text(
        "data_dir: data\nself_entity: {slug: acme, profile: acme.md}\n"
        "trace: {dir: traces}\nalerts: {max_request_cost_usd: 0.5}\n" + extra,
        encoding="utf-8",
    )
    sink = JsonlSink(tmp_path / "traces")
    for e in events:
        sink.write(e)
    return main, cfg


def test_check_lists_alerts_exits_2_and_prints_no_names(tmp_path, capsys):
    main, cfg = _deployment(tmp_path, [request(name=f"ask {SECRET}"), model_call(cost="0.90")])
    assert main(["alerts", "check", "--config", str(cfg), "--since", DAY]) == 2
    out = capsys.readouterr().out
    assert "request-cost" in out and "0.90" in out and "1 alert(s)" in out
    assert "Juniper" not in out


def test_check_with_nothing_to_report_exits_0(tmp_path, capsys):
    main, cfg = _deployment(tmp_path, [request(), model_call(cost="0.01")])
    assert main(["alerts", "check", "--config", str(cfg), "--since", DAY]) == 0
    assert "no alerts" in capsys.readouterr().out


def test_check_leaves_out_alerts_before_since(tmp_path, capsys):
    main, cfg = _deployment(tmp_path, [request(), model_call(cost="0.90")])
    assert main(["alerts", "check", "--config", str(cfg), "--since", "2026-11-07"]) == 0
    capsys.readouterr()


# --- local time --------------------------------------------------------------------------------

JER = zone("Asia/Jerusalem")  # UTC+2 in November
LATE = "2026-11-05T21:30:00.000Z"  # 23:30 local on the 5th
AFTER_MIDNIGHT = "2026-11-05T22:30:00.000Z"  # 00:30 local on the 6th


def spend(trace, ts, cost):
    return [request(trace, ts=ts), model_call(trace, cost=cost, ts=ts)]


def test_the_day_for_the_daily_limit_is_the_local_day():
    events = [*spend("a", LATE, "0.60"), *spend("b", AFTER_MIDNIGHT, "0.60")]
    cfg = quiet(max_daily_cost_usd=Decimal("1.00"))
    (utc,) = evaluate(events, cfg)  # one UTC day holds both
    assert utc.key == "daily-cost:2026-11-05" and "1.20" in utc.message
    assert evaluate(events, cfg, tz=JER) == []  # local: 0.60 on the 5th, 0.60 on the 6th


def test_a_local_day_alert_is_keyed_and_dated_by_the_local_day():
    events = [*spend("a", AFTER_MIDNIGHT, "0.60"), *spend("b", "2026-11-05T22:40:00.000Z", "0.60")]
    (alert,) = evaluate(events, quiet(max_daily_cost_usd=Decimal("1.00")), tz=JER)
    assert alert.key == "daily-cost:2026-11-06" and "2026-11-06" in alert.message


def test_alert_timestamps_stay_utc_so_keys_and_order_do_not_depend_on_the_zone():
    events = spend("a", LATE, "9")
    cfg = quiet(max_request_cost_usd=Decimal("1"))
    assert evaluate(events, cfg)[0].ts == evaluate(events, cfg, tz=JER)[0].ts == LATE


def test_check_prints_local_times_and_since_means_a_local_day(tmp_path, capsys):
    main, cfg = _deployment(
        tmp_path, spend("a", AFTER_MIDNIGHT, "0.90"), extra="timezone: Asia/Jerusalem\n"
    )
    assert main(["alerts", "check", "--config", str(cfg), "--since", "2026-11-06"]) == 2
    out = capsys.readouterr().out
    assert "2026-11-06 00:30:00" in out and "22:30" not in out
    assert main(["alerts", "check", "--config", str(cfg), "--since", "2026-11-07"]) == 0
