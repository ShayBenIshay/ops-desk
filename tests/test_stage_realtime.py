"""The reducer's realtime mode and the live JSON endpoints.

What these tests guard: a live scene keeps the real timing (steps start when things happened, a
thinking or working step stays open until it really ends), steps never change except by closing, and
the endpoints sit behind the same gate, serve no recorded text and write nothing.
"""

import os
import time
from datetime import UTC, datetime, timedelta

import pytest

from opsdesk.config import load_config
from opsdesk.tracing import MemorySink, Tracer
from opsdesk.tracing.cost import PriceTable
from opsdesk.tracing.stage_events import StageEvent, events_from_trace
from opsdesk.tracing.stage_live import StageEmitter, live_dir
from opsdesk.web.app import create_app
from opsdesk.web.stage import steps_from_events
from test_alerts import SECRET
from test_stage import delegated_trace, of
from test_stage_live import hostile_run, one_run
from test_web import write_config

BASE = datetime(2026, 11, 6, 10, 0, 0, tzinfo=UTC)


def at(sec, i, kind, agent="desk", span=None, **kw):
    return StageEvent.make(
        i,
        kind,
        trace="t1",
        span=span or f"s{i}",
        ts=(BASE + timedelta(seconds=sec)).isoformat(timespec="milliseconds"),
        agent=agent,
        **kw,
    )


def realtime(events):
    return steps_from_events(events, "realtime")


# --- reducer: realtime mode --------------------------------------------------------------------


def test_a_thinking_step_stays_open_until_the_model_call_ends():
    start = at(0, 0, "turn_start", span="m1")
    assert realtime([start])[0]["dur"] is None
    closed = realtime([start, at(5, 1, "turn_end", span="m1", outcome="ok")])
    think = of(closed, "think")[0]
    assert think["t"] == 0 and think["dur"] == 5.0


def test_a_very_quick_step_still_lasts_a_beat():
    s = realtime([at(0, 0, "turn_start", span="m1"), at(0.1, 1, "turn_end", span="m1")])
    assert of(s, "think")[0]["dur"] == 0.8


def test_a_step_starts_when_its_event_happened():
    s = realtime([at(0, 0, "run_start"), at(3, 1, "tool_start", agent="finance", name="list_x")])
    assert of(s, "work")[0]["t"] == 3.0


def test_different_actors_overlap_and_one_actor_queues():
    events = [
        at(0, 0, "tool_start", agent="finance", name="a_tool", span="f1"),
        at(0, 1, "tool_start", agent="planner", name="b_tool", span="p1"),
        at(0.2, 3, "needs_you", agent="finance", reason="denied", rule="r"),
        at(0.3, 4, "needs_you", agent="finance", reason="denied", rule="r"),
    ]
    s = realtime(events)
    work = {x["actor"]: x for x in of(s, "work")}
    assert work["finance"]["t"] == 0 and work["planner"]["t"] == 0  # overlap
    guards = of(s, "guard")
    assert guards[0]["t"] == pytest.approx(1.2)  # after finance's own work step
    assert guards[1]["t"] == pytest.approx(guards[0]["t"] + 1.5)  # the same actor waits its turn


def test_a_failed_tool_closes_then_shows_the_sad_face():
    s = realtime(
        [
            at(0, 0, "tool_start", agent="finance", name="a_tool", span="f1"),
            at(2, 1, "tool_end", agent="finance", name="a_tool", span="f1", outcome="error"),
        ]
    )
    assert of(s, "work")[0]["dur"] == 2.0 and of(s, "emote")[0]["emote"] == "sad"


def test_every_step_carries_its_own_index():
    for mode in ("compressed", "realtime"):
        s = steps_from_events(events_from_trace(delegated_trace()), mode)
        assert [x["n"] for x in s] == list(range(len(s)))


def test_compressed_mode_never_leaves_a_step_open():
    s = steps_from_events(events_from_trace(delegated_trace()))
    assert all(x["dur"] is not None for x in s)


def test_an_unknown_mode_is_refused():
    with pytest.raises(ValueError):
        steps_from_events([], "slow")


def test_a_realtime_scene_only_ever_changes_by_closing_an_open_step():
    events = events_from_trace(delegated_trace())
    full = realtime(events)
    for k in range(len(events) + 1):
        part = realtime(events[:k])
        for mine, final in zip(part, full, strict=False):
            if mine["dur"] is None:
                mine, final = {**mine, "dur": 0}, {**final, "dur": 0}
            assert mine == final


def test_interleaved_parallel_delegations_walk_the_desk_once():
    events = [
        at(0, 0, "run_start"),
        at(0.1, 1, "delegate_start", span="d1", target="finance"),
        at(0.1, 2, "delegate_start", span="d2", target="planner"),
        at(0.2, 3, "tool_start", agent="finance", name="a_tool", span="f1"),
        at(0.2, 4, "tool_start", agent="planner", name="b_tool", span="p1"),
        at(1.0, 5, "tool_end", agent="planner", name="b_tool", span="p1", outcome="ok"),
        at(1.5, 6, "tool_end", agent="finance", name="a_tool", span="f1", outcome="ok"),
        at(2.0, 7, "delegate_end", span="d2", target="planner", outcome="ok"),
        at(2.5, 8, "delegate_end", span="d1", target="finance", outcome="ok"),
    ]
    s = realtime(events)
    assert [(x["actor"], x["to"]) for x in of(s, "walk")] == [("desk", "finance")]
    assert {x["actor"] for x in of(s, "work")} == {"finance", "planner"}


# --- endpoints ---------------------------------------------------------------------------------


@pytest.fixture()
def deployment(tmp_path):
    return tmp_path, load_config(write_config(tmp_path))


@pytest.fixture()
def client(deployment):
    return create_app(deployment[1]).test_client()


def watched_tracer(tmp_path):
    emitter = StageEmitter(live_dir(tmp_path / "traces"))
    return Tracer(MemorySink(), prices=PriceTable.load(), observers=[emitter])


def snapshot(folder):
    return sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in folder.rglob("*"))


def test_with_no_live_folder_there_are_no_runs_and_nothing_is_created(deployment, client):
    tmp_path, _ = deployment
    assert client.get("/api/stage/live").get_json() == {"runs": []}
    assert not (tmp_path / "traces" / "live").exists()


def test_a_run_in_progress_is_listed_as_running_then_finished(deployment, client):
    tmp_path, _ = deployment
    tracer = watched_tracer(tmp_path)
    request = tracer.span("request", "desk", "ask:1")
    request.__enter__()
    [run] = client.get("/api/stage/live").get_json()["runs"]
    assert run["trace"] == request.trace_id and run["state"] == "running"
    request.__exit__(None, None, None)
    [run] = client.get("/api/stage/live").get_json()["runs"]
    assert run["state"] == "finished" and run["events"] == 2


def test_a_run_with_no_news_for_ten_minutes_is_stale(deployment, client):
    tmp_path, _ = deployment
    tracer = watched_tracer(tmp_path)
    request = tracer.span("request", "desk", "ask:1")
    request.__enter__()
    path = tmp_path / "traces" / "live" / f"{request.trace_id}.stage.jsonl"
    old = time.time() - 601
    os.utime(path, (old, old))
    assert client.get("/api/stage/live").get_json()["runs"][0]["state"] == "stale"
    os.utime(path, (time.time() - 590, time.time() - 590))
    assert client.get("/api/stage/live").get_json()["runs"][0]["state"] == "running"
    request.__exit__(None, None, None)


def test_the_runs_list_is_newest_first_and_capped_at_five(deployment, client):
    tmp_path, _ = deployment
    tracer = watched_tracer(tmp_path)
    ids = []
    for n in range(7):
        ids.append(one_run(tracer))
        path = tmp_path / "traces" / "live" / f"{ids[-1]}.stage.jsonl"
        os.utime(path, (time.time() - 100 + n, time.time() - 100 + n))
    runs = client.get("/api/stage/live").get_json()["runs"]
    assert [r["trace"] for r in runs] == ids[::-1][:5]


def test_an_open_step_is_sent_again_after_it_closes(deployment, client):
    tmp_path, _ = deployment
    tracer = watched_tracer(tmp_path)
    request = tracer.span("request", "desk", "ask:1")
    request.__enter__()
    call = tracer.span("model_call", "desk", "claude-sonnet-5-5", parent=request)
    call.__enter__()
    first = client.get(f"/api/stage/live/{request.trace_id}").get_json()
    think = [s for s in first["steps"] if s["do"] == "think"][0]
    assert think["dur"] is None and first["state"] == "running"
    assert first["next"] == think["n"]  # ask again from the step that may still change

    call.set_usage("claude-sonnet-5-5", input_tokens=10, output_tokens=5)
    call.__exit__(None, None, None)
    second = client.get(f"/api/stage/live/{request.trace_id}?after={first['next']}").get_json()
    closed = [s for s in second["steps"] if s["n"] == think["n"]][0]
    assert closed["dur"] is not None and closed["t"] == think["t"]
    assert second["next"] >= think["n"]
    request.__exit__(None, None, None)
    done = client.get(f"/api/stage/live/{request.trace_id}?after={second['next']}").get_json()
    assert done["state"] == "finished"


def test_a_prefix_of_the_id_finds_the_run_and_after_skips_what_the_client_has(deployment, client):
    tmp_path, _ = deployment
    trace_id = one_run(watched_tracer(tmp_path))
    everything = client.get(f"/api/stage/live/{trace_id[:6]}").get_json()
    n = len(everything["steps"])
    assert n > 4 and everything["trace"] == trace_id
    tail = client.get(f"/api/stage/live/{trace_id}?after={n - 2}").get_json()
    assert [s["n"] for s in tail["steps"]] == [n - 2, n - 1]
    assert tail["next"] == n
    past = client.get(f"/api/stage/live/{trace_id}?after=9999").get_json()
    assert past["steps"] == [] and past["next"] == n


@pytest.mark.parametrize("after", ["abc", "-5", "", "1.5", "99999999999999999999"])
def test_a_bad_after_value_does_not_break_the_poll(deployment, client, after):
    tmp_path, _ = deployment
    trace_id = one_run(watched_tracer(tmp_path))
    resp = client.get(f"/api/stage/live/{trace_id}?after={after}")
    assert resp.status_code == 200 and resp.get_json()["trace"] == trace_id


def test_a_long_run_is_sent_in_windows_of_at_most_500_steps(deployment, client):
    tmp_path, _ = deployment
    tracer = watched_tracer(tmp_path)
    with tracer.span("request", "desk", "ask:1") as req:
        for _ in range(600):
            with tracer.span("tool_call", "desk", "list_things", parent=req):
                pass
    first = client.get(f"/api/stage/live/{req.trace_id}").get_json()
    assert len(first["steps"]) == 500 and first["next"] == 500
    rest = client.get(f"/api/stage/live/{req.trace_id}?after=500").get_json()
    assert rest["steps"][0]["n"] == 500 and rest["next"] == 500 + len(rest["steps"])


def test_two_runs_with_the_same_prefix_are_ambiguous(deployment, client):
    tmp_path, _ = deployment
    tracer = watched_tracer(tmp_path)
    one_run(tracer)
    one_run(tracer)
    resp = client.get("/api/stage/live/t_")
    assert resp.status_code == 404 and "more than one" in resp.get_json()["error"]


@pytest.mark.parametrize(
    "url",
    [
        "/api/stage/live/nope",
        "/api/stage/live/..",
        "/api/stage/live/%2e%2e",
        "/api/stage/live/..%2Ftraces",
        "/api/stage/live/a%2Fb",
        "/api/stage/live/..%5Cx",
        "/api/stage/live/C%3A%5CWindows",
        "/api/stage/live/" + "x" * 500,
        "/api/stage/live/%00",
    ],
)
def test_an_unsafe_or_unknown_id_is_a_404_that_echoes_nothing(deployment, client, url):
    tmp_path, _ = deployment
    one_run(watched_tracer(tmp_path))
    resp = client.get(url)
    assert resp.status_code == 404
    body = resp.get_data(as_text=True)
    assert "xxxx" not in body and "Windows" not in body and "traces" not in body


def test_the_endpoints_write_nothing(deployment, client):
    tmp_path, _ = deployment
    trace_id = one_run(watched_tracer(tmp_path))
    before = snapshot(tmp_path)
    client.get("/api/stage/live")
    client.get(f"/api/stage/live/{trace_id}")
    client.get(f"/api/stage/live/{trace_id}?after=3")
    assert snapshot(tmp_path) == before


def test_no_recorded_text_reaches_the_live_json(deployment, client):
    tmp_path, _ = deployment
    tracer = Tracer(
        MemorySink(),
        args_mode="full",
        prices=PriceTable.load(),
        observers=[StageEmitter(live_dir(tmp_path / "traces"))],
    )
    trace_id = hostile_run(tracer)
    for url in ("/api/stage/live", f"/api/stage/live/{trace_id}"):
        body = client.get(url).get_data(as_text=True)
        assert "Juniper" not in body and "4411" not in body and SECRET not in body


def test_every_string_in_a_live_scene_is_short_and_plain(deployment, client):
    tmp_path, _ = deployment
    trace_id = hostile_run(watched_tracer(tmp_path))
    steps = client.get(f"/api/stage/live/{trace_id}").get_json()["steps"]
    assert steps
    for step in steps:
        for value in step.values():
            if isinstance(value, str):
                assert len(value) <= 40 and "\n" not in value


# --- the gate and the policy -------------------------------------------------------------------

URLS = ["/api/stage/live", "/api/stage/live/t_abc"]


@pytest.mark.parametrize("url", URLS)
def test_a_non_local_client_or_foreign_host_is_refused(client, url):
    assert client.get(url, environ_overrides={"REMOTE_ADDR": "192.168.1.20"}).status_code == 403
    assert client.get(url, headers={"Host": "evil.example"}).status_code == 403


@pytest.mark.parametrize("url", URLS)
def test_the_live_endpoints_cannot_write_and_keep_the_strict_policy(client, url):
    assert client.post(url).status_code == 405
    assert client.delete(url).status_code == 405
    csp = client.get(url).headers["Content-Security-Policy"]
    assert "script-src" not in csp and "img-src" not in csp and "connect-src" not in csp


def test_every_route_in_the_app_is_read_only(deployment):
    app = create_app(deployment[1])
    for rule in app.url_map.iter_rules():
        # The routes that act (M3) each have their own tests: asking the desk, and the login.
        acting = {"/ask", "/login", "/logout"}
        allowed = {"GET", "HEAD", "OPTIONS"} | ({"POST"} if rule.rule in acting else set())
        assert rule.methods <= allowed, rule.rule


# --- the live page -----------------------------------------------------------------------------


def test_the_live_page_points_at_the_live_endpoints_and_our_own_scripts(client):
    html = client.get("/stage/live").get_data(as_text=True)
    assert 'data-live-url="/api/stage/live"' in html
    assert 'data-live-run-url="/api/stage/live/text/"' in html  # text is on by default
    assert 'data-map-url="/stage-assets/stage-map.json"' in html
    assert "data-scene-url" not in html
    core, art, player = (f"/stage-assets/{n}.js" for n in ("stage-core", "stage-art", "stage"))
    assert html.index(core) < html.index(player) and html.index(art) < html.index(player)


def test_the_live_page_has_no_inline_script_and_no_foreign_host(client):
    import re

    html = client.get("/stage/live").get_data(as_text=True)
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert not re.search(r"on(click|load|error)=", html)
    assert "http://" not in html and "https://" not in html


def test_the_live_page_has_exactly_the_stage_policy(client):
    live = client.get("/stage/live").headers["Content-Security-Policy"]
    replay = client.get("/stage/t1").headers["Content-Security-Policy"]
    assert live == replay and "script-src 'self'" in live
    assert "http" not in live and "data:" not in live and "*" not in live


def test_the_live_page_shows_no_recorded_text_even_with_a_hostile_run(deployment, client):
    tmp_path, _ = deployment
    hostile_run(watched_tracer(tmp_path))
    body = client.get("/stage/live").get_data(as_text=True)
    assert SECRET not in body and "Juniper" not in body


def test_the_live_page_is_behind_the_gate_and_read_only(client):
    assert (
        client.get("/stage/live", environ_overrides={"REMOTE_ADDR": "10.0.0.5"}).status_code == 403
    )
    assert client.get("/stage/live", headers={"Host": "evil.example"}).status_code == 403
    assert client.post("/stage/live").status_code == 405


def test_the_picker_links_to_the_live_stage(client):
    assert 'href="/stage/live"' in client.get("/stage").get_data(as_text=True)


# --- the "running now" notice on the overview --------------------------------------------------


def test_the_overview_says_nothing_when_no_run_is_open(deployment, client):
    tmp_path, _ = deployment
    one_run(watched_tracer(tmp_path))  # finished
    html = client.get("/").get_data(as_text=True)
    assert "running now" not in html
    assert client.get("/api/overview").get_json()["live_running"] == 0


def test_the_overview_links_to_the_live_stage_while_a_run_is_open(deployment, client):
    tmp_path, _ = deployment
    request = watched_tracer(tmp_path).span("request", "desk", "ask:1")
    request.__enter__()
    html = client.get("/").get_data(as_text=True)
    assert "running now" in html and 'href="/stage/live"' in html
    assert client.get("/api/overview").get_json()["live_running"] == 1
    request.__exit__(None, None, None)
    assert "running now" not in client.get("/").get_data(as_text=True)


def test_a_stale_run_is_not_announced_as_running(deployment, client):
    tmp_path, _ = deployment
    request = watched_tracer(tmp_path).span("request", "desk", "ask:1")
    request.__enter__()
    path = tmp_path / "traces" / "live" / f"{request.trace_id}.stage.jsonl"
    old = time.time() - 700
    os.utime(path, (old, old))
    assert "running now" not in client.get("/").get_data(as_text=True)
    request.__exit__(None, None, None)


def test_the_notice_carries_no_recorded_text(deployment, client):
    tmp_path, _ = deployment
    tracer = Tracer(
        MemorySink(),
        args_mode="full",
        prices=PriceTable.load(),
        observers=[StageEmitter(live_dir(tmp_path / "traces"))],
    )
    request = tracer.span("request", "desk", SECRET)
    request.__enter__()
    body = client.get("/").get_data(as_text=True) + client.get("/api/overview").get_data(
        as_text=True
    )
    request.__exit__(None, None, None)
    assert SECRET not in body and "Juniper" not in body
