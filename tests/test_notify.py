"""Delivery of alerts: the Telegram request, dedup state, retry on failure, and the CLI wiring.

Nothing here touches the network: the HTTP layer is a fake and the notifier is injected.
"""

import json
import urllib.error
from datetime import date
from urllib.parse import parse_qs

import pytest

from opsdesk import cli, notify
from opsdesk.alerts import Alert
from opsdesk.notify import NotifyError, TelegramNotifier, format_messages, send_new
from opsdesk.timeutil import zone
from opsdesk.tracing import JsonlSink, read_events
from test_alerts import DAY, SECRET, model_call, request
from test_llm_and_cli import patch_llm, text_response

TOKEN = "123456:SECRET-BOT-TOKEN"
TODAY = date(2026, 11, 6)


def alert(n=1, **kw) -> Alert:
    fields = {
        "key": f"request-cost:t{n}",
        "kind": "request-cost",
        "ts": f"{DAY}T10:0{n}:00.000Z",
        "agent": "desk",
        "trace_id": f"t{n}-aaaaaaaa",
        "message": "request cost $0.90, limit $0.25",
    }
    fields.update(kw)
    return Alert(**fields)


class FakeResponse:
    def __init__(self, status=200):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    def __init__(self, fail_on=(), error=None):
        self.requests = []
        self.fail_on = set(fail_on)  # 1-based call numbers that fail
        self.error = error or urllib.error.URLError("connection refused")

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        if len(self.requests) in self.fail_on:
            raise self.error
        return FakeResponse()


class FakeNotifier:
    def __init__(self, fail_on=()):
        self.sent = []
        self.fail_on = set(fail_on)

    def send(self, text):
        if len(self.sent) + 1 in self.fail_on:
            raise NotifyError("telegram send failed (URLError)")
        self.sent.append(text)


# --- the Telegram request ----------------------------------------------------------------------


def test_telegram_posts_the_text_to_the_bot_api():
    opener = FakeOpener()
    TelegramNotifier(TOKEN, "42", opener=opener).send("hello")
    (req,) = opener.requests
    assert req.full_url == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert parse_qs(req.data.decode()) == {"chat_id": ["42"], "text": ["hello"]}


def test_missing_settings_are_named_but_no_value_is_echoed():
    with pytest.raises(NotifyError) as exc:
        notify.telegram_from_env({"TELEGRAM_BOT_TOKEN": TOKEN})
    assert "TELEGRAM_CHAT_ID" in str(exc.value) and TOKEN not in str(exc.value)
    with pytest.raises(NotifyError, match="TELEGRAM_BOT_TOKEN"):
        notify.telegram_from_env({})


def test_settings_come_from_the_environment():
    n = notify.telegram_from_env({"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": "42"})
    assert isinstance(n, TelegramNotifier)


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError(f"cannot reach https://api.telegram.org/bot{TOKEN}/sendMessage"),
        urllib.error.HTTPError(f"https://api.telegram.org/bot{TOKEN}/x", 401, "no", None, None),
        TimeoutError(TOKEN),
    ],
)
def test_a_failed_send_reports_the_kind_of_error_never_the_token(error):
    n = TelegramNotifier(TOKEN, "42", opener=FakeOpener(fail_on={1}, error=error))
    with pytest.raises(NotifyError) as exc:
        n.send("hello")
    assert TOKEN not in str(exc.value) and "telegram send failed" in str(exc.value)


# --- the message -------------------------------------------------------------------------------


def test_message_lists_each_alert_with_time_kind_agent_numbers_and_short_trace_id():
    (text,) = format_messages([alert(1), alert(2, kind="daily-cost", agent="-", trace_id=None)])
    assert text.startswith("ops-desk: 2 alerts")
    assert "10:01" in text and "request-cost" in text and "[desk]" in text
    assert "$0.90" in text and "trace t1-aaaaa" in text and "t1-aaaaaaaa" not in text
    assert "[-]" not in text


def test_a_long_list_is_split_into_messages_under_the_limit_in_order():
    alerts = [alert(1, key=f"k{i}", message="x" * 300) for i in range(40)]
    texts = format_messages(alerts, limit=1000)
    assert len(texts) > 1 and all(len(t) <= 1000 for t in texts)
    assert sum(t.count("request-cost") for t in texts) == 40


# --- dedup state and retry ---------------------------------------------------------------------


def test_new_alerts_are_sent_once_and_never_again(tmp_path):
    state, notifier = tmp_path / "sent.json", FakeNotifier()
    first = send_new([alert(1), alert(2)], notifier, state, TODAY)
    again = send_new([alert(1), alert(2)], notifier, state, TODAY)
    assert (len(first.sent), first.error) == (2, None)
    assert again.sent == [] and again.error is None
    assert len(notifier.sent) == 1
    assert set(json.loads(state.read_text())) == {"request-cost:t1", "request-cost:t2"}


def test_only_the_new_alerts_are_sent_next_time(tmp_path):
    state, notifier = tmp_path / "sent.json", FakeNotifier()
    send_new([alert(1)], notifier, state, TODAY)
    result = send_new([alert(1), alert(2)], notifier, state, TODAY)
    assert [a.key for a in result.sent] == ["request-cost:t2"]


def test_a_failed_send_records_nothing_so_the_next_run_retries(tmp_path):
    state = tmp_path / "sent.json"
    failing = send_new([alert(1)], FakeNotifier(fail_on={1}), state, TODAY)
    assert failing.sent == [] and "telegram send failed" in failing.error
    assert not state.exists() or json.loads(state.read_text()) == {}
    retry = send_new([alert(1)], FakeNotifier(), state, TODAY)
    assert [a.key for a in retry.sent] == ["request-cost:t1"]


def test_when_a_later_message_fails_the_earlier_ones_stay_recorded(tmp_path):
    state = tmp_path / "sent.json"
    alerts = [alert(1, key=f"k{i}", message="x" * 300) for i in range(8)]
    result = send_new(alerts, FakeNotifier(fail_on={2}), state, TODAY, limit=1000)
    recorded = set(json.loads(state.read_text()))
    assert result.error and 0 < len(recorded) < 8
    assert recorded == {a.key for a in result.sent}
    retry = send_new(alerts, FakeNotifier(), state, TODAY, limit=1000)
    assert len(retry.sent) == 8 - len(recorded)


def test_dry_run_sends_nothing_and_writes_no_state(tmp_path):
    state, notifier = tmp_path / "sent.json", FakeNotifier()
    result = send_new([alert(1)], notifier, state, TODAY, dry_run=True)
    assert [a.key for a in result.pending] == ["request-cost:t1"]
    assert notifier.sent == [] and not state.exists()


def test_an_unreadable_state_file_means_nothing_was_sent_yet(tmp_path):
    state = tmp_path / "sent.json"
    state.write_text("{not json", encoding="utf-8")
    assert len(send_new([alert(1)], FakeNotifier(), state, TODAY).sent) == 1


def test_old_state_entries_are_pruned(tmp_path):
    state = tmp_path / "sent.json"
    state.write_text(json.dumps({"old": "2026-09-01", "recent": "2026-11-01"}), encoding="utf-8")
    send_new([alert(1)], FakeNotifier(), state, TODAY)
    assert set(json.loads(state.read_text())) == {"recent", "request-cost:t1"}


def test_the_notifier_is_not_needed_when_there_is_nothing_new(tmp_path):
    result = send_new([], None, tmp_path / "sent.json", TODAY)
    assert result.sent == [] and result.error is None


# --- opsdesk alerts check --send ---------------------------------------------------------------


@pytest.fixture()
def deployment(tmp_path):
    (tmp_path / "data").mkdir()
    cfg = tmp_path / "c.yaml"
    cfg.write_text(
        "data_dir: data\nself_entity: {slug: acme, profile: acme.md}\n"
        "trace: {dir: traces}\nalerts: {max_request_cost_usd: 0.5}\n",
        encoding="utf-8",
    )
    sink = JsonlSink(tmp_path / "traces")
    for e in [request(name=f"ask {SECRET}"), model_call(cost="0.90")]:
        sink.write(e)
    return cfg


def use_notifier(monkeypatch, notifier):
    monkeypatch.setattr(notify, "telegram_from_env", lambda environ=None: notifier)


def test_send_delivers_new_alerts_once_and_keeps_names_out(deployment, monkeypatch, capsys):
    notifier = FakeNotifier()
    use_notifier(monkeypatch, notifier)
    argv = ["alerts", "check", "--config", str(deployment), "--since", DAY, "--send"]
    assert cli.main(argv) == 2
    assert cli.main(argv) == 2  # still listed, but not sent again
    assert len(notifier.sent) == 1
    assert "request-cost" in notifier.sent[0] and "Juniper" not in notifier.sent[0]
    assert "sent 1" in capsys.readouterr().out


def test_without_send_nothing_is_sent_or_recorded(deployment, monkeypatch, tmp_path):
    notifier = FakeNotifier()
    use_notifier(monkeypatch, notifier)
    cli.main(["alerts", "check", "--config", str(deployment), "--since", DAY])
    assert notifier.sent == [] and not (tmp_path / "alerts-sent.json").exists()


def test_dry_run_says_what_it_would_send(deployment, monkeypatch, capsys, tmp_path):
    notifier = FakeNotifier()
    use_notifier(monkeypatch, notifier)
    argv = ["alerts", "check", "--config", str(deployment), "--since", DAY, "--dry-run"]
    assert cli.main(argv) == 2
    assert "would send 1" in capsys.readouterr().out
    assert notifier.sent == [] and not (tmp_path / "alerts-sent.json").exists()


def test_missing_telegram_settings_are_reported_by_name(deployment, monkeypatch, capsys):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    argv = ["alerts", "check", "--config", str(deployment), "--since", DAY, "--send"]
    assert cli.main(argv) == 1
    assert "TELEGRAM_BOT_TOKEN" in capsys.readouterr().err


def test_no_alerts_means_no_notifier_is_needed(deployment, monkeypatch):
    def boom(environ=None):
        raise AssertionError("notifier should not be built")

    monkeypatch.setattr(notify, "telegram_from_env", boom)
    argv = ["alerts", "check", "--config", str(deployment), "--since", "2026-11-07", "--send"]
    assert cli.main(argv) == 0


def test_a_failed_send_exits_1_and_the_next_run_retries(deployment, monkeypatch, capsys):
    use_notifier(monkeypatch, FakeNotifier(fail_on={1}))
    argv = ["alerts", "check", "--config", str(deployment), "--since", DAY, "--send"]
    assert cli.main(argv) == 1
    assert "telegram send failed" in capsys.readouterr().err
    good = FakeNotifier()
    use_notifier(monkeypatch, good)
    assert cli.main(argv) == 2 and len(good.sent) == 1


# --- sending after an ask ----------------------------------------------------------------------


def ask_config(tmp_path, acme_config, send_after_ask, text=True):
    path = tmp_path / "ops-desk.config.yaml"
    path.write_text(
        f"data_dir: {acme_config.data_dir.as_posix()}\n"
        "self_entity: {slug: acme-internal, profile: acme-internal.md}\n"
        f"trace: {{dir: {(tmp_path / 'traces').as_posix()}, args: hash}}\n"
        f"alerts: {{send_after_ask: {str(send_after_ask).lower()}, max_request_latency_s: -1}}\n"
        f"stage: {{text: {str(text).lower()}}}\n",
        encoding="utf-8",
    )
    return path


def test_ask_sends_alerts_only_when_the_config_opts_in(acme_config, tmp_path, monkeypatch):
    notifier = FakeNotifier()
    use_notifier(monkeypatch, notifier)
    patch_llm(monkeypatch, [text_response("hi")])
    cli.main(["ask", "--config", str(ask_config(tmp_path, acme_config, False)), "hello"])
    assert notifier.sent == []


def test_ask_sends_the_alerts_its_own_run_caused(acme_config, tmp_path, monkeypatch, capsys):
    notifier = FakeNotifier()
    use_notifier(monkeypatch, notifier)
    patch_llm(monkeypatch, [text_response("hi")])
    code = cli.main(["ask", "--config", str(ask_config(tmp_path, acme_config, True)), "hello"])
    out = capsys.readouterr().out
    assert code == 0 and out.strip() == "hi"
    assert len(notifier.sent) == 1 and "latency" in notifier.sent[0]
    assert 'Q: "hello"' in notifier.sent[0]  # stage.text is on by default: the question goes along
    assert read_events(tmp_path / "traces")  # the run was traced as usual


def test_with_the_text_switch_off_the_alert_carries_no_question(
    acme_config, tmp_path, monkeypatch, capsys
):
    notifier = FakeNotifier()
    use_notifier(monkeypatch, notifier)
    patch_llm(monkeypatch, [text_response("hi")])
    config = ask_config(tmp_path, acme_config, True, text=False)
    assert cli.main(["ask", "--config", str(config), "hello"]) == 0
    capsys.readouterr()
    assert len(notifier.sent) == 1 and "latency" in notifier.sent[0]
    assert "hello" not in notifier.sent[0] and "Q:" not in notifier.sent[0]


def test_a_send_failure_after_ask_is_a_warning_not_a_failed_ask(
    acme_config, tmp_path, monkeypatch, capsys
):
    use_notifier(monkeypatch, FakeNotifier(fail_on={1}))
    patch_llm(monkeypatch, [text_response("hi")])
    code = cli.main(["ask", "--config", str(ask_config(tmp_path, acme_config, True)), "hello"])
    out, err = capsys.readouterr()
    assert code == 0 and out.strip() == "hi"
    assert "warning: alert not sent" in err


def test_ask_does_not_fail_when_telegram_is_not_configured(
    acme_config, tmp_path, monkeypatch, capsys
):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    patch_llm(monkeypatch, [text_response("hi")])
    code = cli.main(["ask", "--config", str(ask_config(tmp_path, acme_config, True)), "hello"])
    assert code == 0 and "TELEGRAM_BOT_TOKEN" in capsys.readouterr().err


def test_state_file_defaults_next_to_the_config(tmp_path):
    from opsdesk.config import load_config

    (tmp_path / "data").mkdir()
    cfg = tmp_path / "c.yaml"
    cfg.write_text("data_dir: data\nself_entity: {slug: a, profile: a.md}\n", encoding="utf-8")
    assert load_config(cfg).alerts.state_file == (tmp_path / "alerts-sent.json").resolve()
    assert load_config(cfg).alerts.send_after_ask is False


def test_message_times_are_local_and_the_header_names_the_zone():
    jer = zone("Asia/Jerusalem")
    (text,) = format_messages([alert(1, ts=f"{DAY}T13:18:00.000Z")], tz=jer)
    assert "15:18" in text and "13:18" not in text
    assert text.splitlines()[0] == "ops-desk: 1 alert (times Asia/Jerusalem)"
    (utc,) = format_messages([alert(1, ts=f"{DAY}T13:18:00.000Z")])
    assert utc.splitlines()[0] == "ops-desk: 1 alert (times UTC)"


def test_send_new_uses_the_zone_in_what_it_sends(tmp_path):
    notifier = FakeNotifier()
    one = [alert(1, ts=f"{DAY}T13:18:00.000Z")]
    send_new(one, notifier, tmp_path / "s.json", TODAY, tz=zone("Asia/Jerusalem"))
    assert "15:18" in notifier.sent[0]
