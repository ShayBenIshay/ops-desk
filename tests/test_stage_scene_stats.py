"""Facts, recap and roster inside the stage's JSON (inspector design, steps B and E).

What these tests guard: the scene responses (replay and live, open and text routes) carry the new
additive keys with the right times, the totals agree with the header, nothing recorded leaks, and
the existing keys are unchanged.
"""

import json

import pytest

from opsdesk.config import load_config
from opsdesk.web.app import create_app
from opsdesk.web.stage import build_scene
from test_alerts import SECRET, denial, model_call, request
from test_stage import delegated_trace, tool_call
from test_stage_live import one_run
from test_stage_realtime import watched_tracer
from test_web import record, write_config

POLICY = """
policy:
  agents:
    main: {max_risk: read, tools: [list_clients]}
"""


@pytest.fixture()
def deployment(tmp_path):
    return tmp_path, load_config(write_config(tmp_path, POLICY))


@pytest.fixture()
def client(deployment):
    tmp_path, config = deployment
    record(
        tmp_path,
        [
            *delegated_trace(),
            request("t2", agent="main", name=SECRET, args={"q": SECRET}),
            model_call("t2", n=2, agent="main", cost="0.0123"),
            tool_call("t2", n=3, agent="main", outcome="denied", args={"c": SECRET}),
            denial("t2", n=4, rule="no-agent-receipts", parent="t2-t3", agent="main"),
        ],
    )
    return create_app(config).test_client()


# --- B: the replay scene ------------------------------------------------------------------------


def test_the_scene_gains_facts_and_a_recap_and_keeps_its_old_keys():
    scene = build_scene(delegated_trace(), "t1")
    assert {"trace_id", "summary", "steps", "facts", "recap"} <= set(scene)
    assert scene["recap"]["finished"] is True


def test_every_fact_has_a_time_inside_the_scene_and_times_never_go_backwards():
    scene = build_scene(delegated_trace(), "t1")
    end = max(s["t"] + s["dur"] for s in scene["steps"])
    times = [f["t"] for f in scene["facts"]]
    assert times == sorted(times)
    assert all(0 <= t <= end for t in times)


def test_a_denial_counts_when_its_guard_appears_and_a_proposal_when_its_paper_flies():
    trace = [
        request(),
        tool_call(n=3, name="propose_task_update", agent="desk"),
        tool_call(n=4, agent="desk", outcome="denied"),
        denial(n=5, parent="t1-t4", agent="desk"),
    ]
    scene = build_scene(trace, "t1")
    guard = [s for s in scene["steps"] if s["do"] == "guard"][0]
    paper = [s for s in scene["steps"] if s["do"] == "paper"][0]
    facts = {f["kind"]: f for f in scene["facts"]}
    assert facts["denied"]["t"] == guard["t"]
    assert facts["proposal"]["t"] == paper["t"]


def test_a_finished_tool_counts_when_its_work_step_ends():
    scene = build_scene(delegated_trace(), "t1")
    work = [s for s in scene["steps"] if s["do"] == "work"][0]
    fact = [f for f in scene["facts"] if f["kind"] == "tool_call"][0]
    assert fact["t"] == pytest.approx(work["t"] + work["dur"])


def test_the_final_run_cost_equals_the_recap_total_and_the_header():
    scene = build_scene(delegated_trace(), "t1")
    assert scene["facts"][-1]["run_cost"] == scene["recap"]["cost_usd"]
    assert scene["recap"]["cost_usd"] == scene["summary"]["cost_usd"]


def test_a_hostile_trace_leaks_nothing_through_the_new_keys():
    trace = [
        request(name=SECRET, error=SECRET, args={"q": SECRET}),
        model_call(n=2, cost="0.1", error=SECRET),
        tool_call(n=3, name=f"x {SECRET}", error=SECRET, args={"c": SECRET}, meta={"n": SECRET}),
    ]
    scene = build_scene(trace, "t1")
    blob = json.dumps({k: scene[k] for k in ("facts", "recap")})
    assert SECRET not in blob and "Juniper" not in blob


# --- B: the HTTP responses ----------------------------------------------------------------------


@pytest.mark.parametrize("url", ["/api/stage/t1", "/api/stage/text/t1", "/api/stage/t2"])
def test_the_replay_routes_carry_facts_recap_and_roster(client, url):
    data = client.get(url).get_json()
    assert data["facts"] is not None and data["recap"]["finished"] is True
    assert [r["agent"] for r in data["roster"]] == ["main"]
    assert data["roster"][0]["tools"] == ["list_clients"]
    assert data["roster"][0]["max_risk"] == "read"


@pytest.mark.parametrize("url", ["/api/stage/t1", "/api/stage/text/t1", "/api/stage/t2"])
def test_the_new_keys_carry_no_recorded_text(client, url):
    data = client.get(url).get_json()
    blob = json.dumps({k: data[k] for k in ("facts", "recap", "roster")})
    assert SECRET not in blob and "Juniper" not in blob


def test_a_denial_shows_up_in_the_recap_of_the_response(client):
    recap = client.get("/api/stage/t2").get_json()["recap"]
    assert recap["denied"] == {"count": 1, "rules": ["no-agent-receipts"]}


def test_with_no_policy_in_the_config_the_roster_still_lists_the_agents(tmp_path):
    config = load_config(write_config(tmp_path))
    record(tmp_path, delegated_trace())
    data = create_app(config).test_client().get("/api/stage/t1").get_json()
    assert [r["agent"] for r in data["roster"]] == ["main"]
    assert data["roster"][0]["tools"] == [] and data["roster"][0]["max_risk"] == "read"


def test_every_route_stays_get_only(deployment):
    app = create_app(deployment[1])
    for rule in app.url_map.iter_rules():
        # The routes that act (M3) each have their own tests: asking the desk, and the login.
        acting = {"/ask", "/login", "/logout"}
        allowed = {"GET", "HEAD", "OPTIONS"} | ({"POST"} if rule.rule in acting else set())
        assert rule.methods <= allowed, rule.rule


# --- E: the live responses ----------------------------------------------------------------------


@pytest.mark.parametrize("prefix", ["/api/stage/live/", "/api/stage/live/text/"])
def test_the_live_routes_carry_facts_recap_and_roster(deployment, client, prefix):
    tmp_path, _ = deployment
    trace_id = one_run(watched_tracer(tmp_path))
    data = client.get(f"{prefix}{trace_id}").get_json()
    assert data["recap"]["finished"] is True and data["facts"]
    assert data["facts"][-1]["run_cost"] == data["recap"]["cost_usd"]
    assert [r["agent"] for r in data["roster"]] == ["main"]


def test_a_running_live_run_has_an_unfinished_recap(deployment, client):
    tmp_path, _ = deployment
    tracer = watched_tracer(tmp_path)
    req = tracer.span("request", "desk", "ask:1")
    req.__enter__()
    data = client.get(f"/api/stage/live/{req.trace_id}").get_json()
    assert data["state"] == "running"
    assert data["recap"]["finished"] is False and data["recap"]["duration_s"] is None
    req.__exit__(None, None, None)


def test_live_facts_are_always_the_whole_list_whatever_after_says(deployment, client):
    tmp_path, _ = deployment
    trace_id = one_run(watched_tracer(tmp_path))
    full = client.get(f"/api/stage/live/{trace_id}").get_json()
    tail = client.get(f"/api/stage/live/{trace_id}?after=3").get_json()
    assert tail["facts"] == full["facts"]
