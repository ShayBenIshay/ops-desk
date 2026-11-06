"""Dashboard phase 4d: the overview (today, 7-day trend, cost by agent and model, alerts) and the
proposals page, which shows metadata only (never a rationale or a diff: those contain record text).
"""

import hashlib
import json
from datetime import date

import pytest

from opsdesk.config import load_config
from opsdesk.proposals import Proposal, ProposalStore
from opsdesk.web.app import create_app
from opsdesk.web.data import overview
from test_alerts import DAY, SECRET, denial, ev, model_call, request, tool_call
from test_web import record, write_config

TODAY = date(2026, 11, 6)


def at(day: str, hhmm: str = "10:00") -> dict:
    return {"ts": f"{day}T{hhmm}:00.000Z"}


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def trace(tid, day, cost="0.10", agent="desk", model="claude-sonnet-5-5", **req):
    """A request with one model call, both on ``day``."""
    return [
        request(tid, agent=agent, **at(day), **req),
        model_call(tid, cost=cost, agent=agent, name=model, input_tokens=100, output_tokens=20,
                   **at(day)),
    ]  # fmt: skip


def stats(events, days=7):
    return overview(events, TODAY, days=days)


# --- the numbers -------------------------------------------------------------------------------


def test_today_and_the_window_count_requests_cost_errors_and_denials():
    events = [
        *trace("a", DAY, cost="0.30"),
        *trace("b", DAY, cost="0.20", outcome="error"),
        *trace("c", "2026-11-04", cost="0.50"),
        denial("a", n=4, **at(DAY)),
    ]
    data = stats(events)
    today = data["days"][-1]
    assert today["day"] == DAY
    assert (today["requests"], today["errors"], today["denials"]) == (2, 1, 1)
    assert today["cost_usd"] == "0.5000"
    assert data["totals"]["requests"] == 3 and data["totals"]["cost_usd"] == "1.0000"


def test_the_window_has_one_entry_per_day_oldest_first_including_quiet_days():
    data = stats(trace("a", "2026-11-03"))
    assert [d["day"] for d in data["days"]] == [
        "2026-10-31", "2026-11-01", "2026-11-02", "2026-11-03",
        "2026-11-04", "2026-11-05", "2026-11-06",
    ]  # fmt: skip
    assert [d["requests"] for d in data["days"]] == [0, 0, 0, 1, 0, 0, 0]


def test_events_outside_the_window_are_left_out():
    events = [*trace("old", "2026-10-30", cost="9"), *trace("new", DAY, cost="0.1")]
    data = stats(events)
    assert data["totals"]["requests"] == 1 and data["totals"]["cost_usd"] == "0.1000"


def test_a_nested_specialist_request_is_not_counted_as_another_request():
    events = [
        request("a", **at(DAY)),
        ev(trace="a", span="a-nested", seq=5, parent_span_id="a-t3", agent="finance", **at(DAY)),
        model_call("a", cost="0.1", **at(DAY)),
    ]
    assert stats(events)["days"][-1]["requests"] == 1


def test_a_tool_error_is_not_counted_as_an_error_but_a_failed_model_call_is():
    ok = [request("a", **at(DAY)), model_call("a", **at(DAY)),
          tool_call("a", outcome="error", **at(DAY))]  # fmt: skip
    bad = [request("b", **at(DAY)), model_call("b", outcome="error", **at(DAY))]
    assert stats(ok)["days"][-1]["errors"] == 0
    assert stats(bad)["days"][-1]["errors"] == 1


def test_cost_is_split_by_agent_and_by_model_biggest_first():
    events = [
        *trace("a", DAY, cost="0.10", agent="finance", model="claude-sonnet-5-5"),
        *trace("b", DAY, cost="0.30", agent="planner", model="claude-sonnet-5-5"),
        *trace("c", DAY, cost="0.05", agent="desk", model="claude-haiku-4-5"),
    ]
    data = stats(events)
    assert [(r["agent"], r["cost_usd"]) for r in data["by_agent"]] == [
        ("planner", "0.3000"), ("finance", "0.1000"), ("desk", "0.0500"),
    ]  # fmt: skip
    assert [(r["model"], r["cost_usd"], r["model_calls"]) for r in data["by_model"]] == [
        ("claude-sonnet-5-5", "0.4000", 2), ("claude-haiku-4-5", "0.0500", 1),
    ]  # fmt: skip


def test_an_unpriced_model_call_adds_tokens_but_no_cost():
    call = model_call("a", **at(DAY), input_tokens=500, output_tokens=50).model_copy(
        update={"cost_usd": None}
    )
    data = stats([request("a", **at(DAY)), call])
    assert data["totals"]["cost_usd"] == "0.0000" and data["totals"]["input_tokens"] == 500


def test_latency_summary_uses_top_level_requests_only():
    events = [
        *trace("a", DAY, latency_ms=1000.0),
        *trace("b", DAY, latency_ms=3000.0),
        ev(trace="b", span="b-n", seq=7, parent_span_id="b-t3", latency_ms=99999.0, **at(DAY)),
    ]
    data = stats(events)
    assert data["avg_latency_ms"] == 2000.0 and data["slowest_ms"] == 3000.0


def test_bars_are_scaled_to_the_busiest_day_and_money_is_never_a_float():
    events = [*trace("a", DAY, cost="0.40"), *trace("b", "2026-11-05", cost="0.10")]
    days = {d["day"]: d for d in stats(events)["days"]}
    assert days[DAY]["cost_pct"] == 100 and days["2026-11-05"]["cost_pct"] == 25
    assert days["2026-11-01"]["cost_pct"] == 0
    json.dumps(stats(events))  # plain data, serializable: no Decimal slipped through


def test_an_empty_history_gives_zeros_not_errors():
    data = stats([])
    assert data["totals"]["requests"] == 0 and data["avg_latency_ms"] is None
    assert data["by_agent"] == [] and len(data["days"]) == 7


# --- the page ----------------------------------------------------------------------------------


@pytest.fixture()
def deployment(tmp_path):
    cfg = write_config(tmp_path)
    return tmp_path, load_config(cfg)


def client_for(config):
    return create_app(config, today=lambda: TODAY).test_client()


def test_the_overview_is_the_home_page_and_shows_today_and_alerts(deployment):
    tmp_path, config = deployment
    record(
        tmp_path,
        [
            *trace("a", DAY, cost="0.30", agent="finance"),
            *trace("b", DAY, cost="6.00", outcome="error", name=f"ask {SECRET}"),
            denial("a", n=4, **at(DAY)),
        ],
    )
    html = client_for(config).get("/").get_data(as_text=True)
    assert "Overview" in html and "6.3000" in html and "finance" in html
    assert "daily-cost" in html and "request-cost" in html  # alerts that fire on this data
    assert "$5.00" in html  # the configured daily limit is shown beside the day's spend
    assert 'href="/traces"' in html and 'href="/proposals"' in html
    assert 'href="/traces/a"' in html  # an alert links to its trace
    assert "Juniper" not in html  # request names (questions) are not part of the overview


def alert_row(html: str, key: str) -> str:
    start = html.index(f'data-alert="{key}"')
    return html[start : html.index("</tr>", start)]


def test_alerts_show_whether_they_were_already_sent(deployment):
    tmp_path, config = deployment
    record(tmp_path, trace("a", DAY, cost="6.00"))
    config.alerts.state_file.write_text(json.dumps({"request-cost:a": DAY}), encoding="utf-8")
    html = client_for(config).get("/").get_data(as_text=True)
    assert ">sent<" in alert_row(html, "request-cost:a")
    assert "not sent" in alert_row(html, f"daily-cost:{DAY}")


def test_a_quiet_deployment_renders_with_no_alerts(deployment):
    html = client_for(deployment[1]).get("/").get_data(as_text=True)
    assert "No alerts" in html and "0.0000" in html


def test_the_overview_json_matches_the_page_data(deployment):
    tmp_path, config = deployment
    record(tmp_path, trace("a", DAY, cost="0.20"))
    data = client_for(config).get("/api/overview").get_json()
    assert data["days"][-1]["cost_usd"] == "0.2000"
    assert data["proposals"] == {"total": 0, "pending": 0}
    assert data["alerts"] == []


# --- proposals ---------------------------------------------------------------------------------

BEFORE = "- id: T-1\n  status: open\n"
AFTER = "- id: T-1\n  status: done\n"
RATIONALE = "Because Juniper Cafe asked for it"
DIFF = (
    "--- a/tasks.yaml\n+++ b/tasks.yaml\n@@ -1,2 +1,2 @@\n"
    " - id: T-1\n-  status: open\n+  status: done\n"
)


def file_proposal(config, pid="p-20261106-aaaa", file="tasks.yaml", base=BEFORE, result=AFTER):
    p = Proposal(
        id=pid, tool="propose_task_update", file=file, rationale=RATIONALE, diff=DIFF,
        rules_checked=["append-only"], created=f"{DAY}T09:00:00+00:00",
        base_sha256=sha(base), result_sha256=sha(result),
    )  # fmt: skip
    ProposalStore(config.proposals_dir).save(p)
    return p


def put_data(config, text):
    (config.data_dir / "tasks.yaml").write_text(text, encoding="utf-8", newline="")


def test_the_proposals_page_lists_metadata_and_status(deployment):
    _, config = deployment
    put_data(config, BEFORE)
    file_proposal(config)
    html = client_for(config).get("/proposals").get_data(as_text=True)
    assert "p-20261106-aaaa" in html and "tasks.yaml" in html and "propose_task_update" in html
    assert "pending" in html and "+1" in html and "-1" in html  # size of the change only


def test_status_follows_the_data_file_applied_and_stale(deployment):
    _, config = deployment
    file_proposal(config)
    put_data(config, AFTER)
    assert "applied" in client_for(config).get("/proposals").get_data(as_text=True)
    put_data(config, "- id: T-1\n  status: blocked\n")
    assert "stale" in client_for(config).get("/proposals").get_data(as_text=True)


def test_two_pending_proposals_on_one_file_are_flagged_as_conflicting(deployment):
    _, config = deployment
    put_data(config, BEFORE)
    file_proposal(config, pid="p-20261106-aaaa")
    file_proposal(config, pid="p-20261106-bbbb")
    html = client_for(config).get("/proposals").get_data(as_text=True)
    assert "conflicts with" in html


def test_the_proposals_page_never_shows_a_rationale_or_a_diff(deployment):
    _, config = deployment
    put_data(config, BEFORE)
    file_proposal(config)
    c = client_for(config)
    for url in ("/proposals", "/api/proposals", "/"):
        body = c.get(url).get_data(as_text=True)
        assert "Juniper" not in body and "status: open" not in body and "@@" not in body, url


def test_proposals_json_and_empty_state(deployment):
    _, config = deployment
    assert "No proposals" in client_for(config).get("/proposals").get_data(as_text=True)
    put_data(config, BEFORE)
    file_proposal(config)
    (row,) = client_for(config).get("/api/proposals").get_json()
    assert row["id"] == "p-20261106-aaaa" and row["status"] == "pending"
    assert (row["added"], row["removed"]) == (1, 1)
    assert set(row) == {"id", "created", "tool", "file", "status", "added", "removed"}


def test_the_overview_counts_pending_proposals(deployment):
    _, config = deployment
    put_data(config, BEFORE)
    file_proposal(config)
    data = client_for(config).get("/api/overview").get_json()
    assert data["proposals"] == {"total": 1, "pending": 1}


def test_viewing_never_changes_proposals_or_data(deployment):
    _, config = deployment
    put_data(config, BEFORE)
    file_proposal(config)

    def digest():
        return {
            str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for d in (config.data_dir, config.proposals_dir)
            for p in d.rglob("*")
            if p.is_file()
        }

    before = digest()
    c = client_for(config)
    for url in ("/", "/proposals", "/api/overview", "/api/proposals"):
        c.get(url)
    assert digest() == before


def test_the_new_pages_are_closed_to_other_machines(deployment):
    _, config = deployment
    c = client_for(config)
    for url in ("/", "/proposals", "/api/overview", "/api/proposals"):
        resp = c.get(url, environ_overrides={"REMOTE_ADDR": "10.0.0.9"})
        assert resp.status_code == 403, url


def test_a_damaged_proposal_file_is_reported_without_breaking_the_pages(deployment):
    _, config = deployment
    config.proposals_dir.mkdir(parents=True)
    (config.proposals_dir / "broken.json").write_text("{not a proposal", encoding="utf-8")
    c = client_for(config)
    assert "could not be read" in c.get("/proposals").get_data(as_text=True)
    home = c.get("/")
    assert home.status_code == 200 and "could not be read" in home.get_data(as_text=True)
    assert c.get("/api/proposals").get_json() == []


# --- local time --------------------------------------------------------------------------------


def after_midnight_locally(events):
    """The same events, moved to 22:30 UTC on the 5th = 00:30 on the 6th in Jerusalem."""
    return [e.model_copy(update={"ts": "2026-11-05T22:30:00.000Z"}) for e in events]


def test_days_are_cut_at_local_midnight_when_a_zone_is_given():
    from opsdesk.timeutil import zone

    events = after_midnight_locally(trace("a", DAY, cost="0.40"))
    utc_days = {d["day"]: d for d in overview(events, TODAY)["days"]}
    local = {d["day"]: d for d in overview(events, TODAY, tz=zone("Asia/Jerusalem"))["days"]}
    assert utc_days["2026-11-05"]["requests"] == 1 and utc_days[DAY]["requests"] == 0
    assert local["2026-11-05"]["requests"] == 0 and local[DAY]["requests"] == 1
    assert local[DAY]["cost_usd"] == "0.4000"


def test_the_overview_page_uses_the_zone_for_today_and_for_alert_times(tmp_path):
    config = load_config(write_config(tmp_path, "timezone: Asia/Jerusalem\n"))
    record(tmp_path, after_midnight_locally(trace("a", DAY, cost="6.00")))
    client = create_app(config, today=lambda: TODAY).test_client()
    assert client.get("/api/overview").get_json()["days"][-1]["requests"] == 1
    html = client.get("/").get_data(as_text=True)
    assert "2026-11-06 00:30:00" in html and "Asia/Jerusalem" in html
