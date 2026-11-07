"""The text routes and the `sensitive` tier.

What these tests guard: record text is served only by the text routes, only to this machine, only
with the switch on; every other route and page stays text-free even when a transcript exists; the
pages pick the right routes; nothing here can write.
"""

import re

import pytest
from flask import Flask

from opsdesk.config import load_config
from opsdesk.tracing import JsonlSink, Tracer
from opsdesk.tracing.cost import PriceTable
from opsdesk.tracing.stage_live import StageEmitter, live_dir, transcripts_dir
from opsdesk.web import access
from opsdesk.web.app import create_app
from test_alerts import SECRET
from test_stage_capture import ANSWER, QUESTION, conversation
from test_web import write_config


def deployment(tmp_path, extra=""):
    return load_config(write_config(tmp_path, extra))


def run_with_text(tmp_path):
    """One conversation, recorded the way the real agent records it (traces, live, transcript)."""
    trace_dir = tmp_path / "traces"
    tracer = Tracer(
        JsonlSink(trace_dir),
        prices=PriceTable.load(),
        observers=[StageEmitter(live_dir(trace_dir), text_directory=transcripts_dir(trace_dir))],
    )
    top, _, _ = conversation(tracer)
    return top.trace_id


@pytest.fixture()
def world(tmp_path):
    trace_id = run_with_text(tmp_path)
    client = create_app(deployment(tmp_path)).test_client()
    return client, trace_id


@pytest.fixture()
def world_off(tmp_path):
    trace_id = run_with_text(tmp_path)
    client = create_app(deployment(tmp_path, "stage: {text: false}\n")).test_client()
    return client, trace_id


def speaks(scene):
    return [s for s in scene["steps"] if s["do"] == "speak"]


# --- the tier ----------------------------------------------------------------------------------


def make_app(enabled):
    app = Flask(__name__)
    access.install(app, sensitive_enabled=lambda: enabled)

    @app.get("/open")
    @access.page()
    def open_page():
        return "open"

    @app.get("/secret")
    @access.page(tier="sensitive")
    def secret_page():
        return "secret"

    @app.get("/untagged")
    def untagged():
        return "untagged"

    return app.test_client()


def test_a_sensitive_page_needs_the_switch_on():
    assert make_app(True).get("/secret").status_code == 200
    assert make_app(False).get("/secret").status_code == 403


def test_a_sensitive_page_still_needs_a_local_client_and_host():
    client = make_app(True)
    assert client.get("/secret", environ_overrides={"REMOTE_ADDR": "10.0.0.5"}).status_code == 403
    assert client.get("/secret", headers={"Host": "evil.example"}).status_code == 403


def test_open_pages_do_not_depend_on_the_switch_and_untagged_pages_stay_refused():
    for enabled in (True, False):
        client = make_app(enabled)
        assert client.get("/open").status_code == 200
        assert client.get("/untagged").status_code == 403


def test_a_tier_nobody_defined_is_refused():
    app = Flask(__name__)
    access.install(app, sensitive_enabled=lambda: True)

    @app.get("/odd")
    @access.page(tier="admin")
    def odd():
        return "odd"

    assert app.test_client().get("/odd").status_code == 403


# --- the text routes ---------------------------------------------------------------------------


def test_the_replay_text_route_carries_the_questions_and_answers(world):
    client, trace_id = world
    scene = client.get(f"/api/stage/text/{trace_id}").get_json()
    texts = [s["text"] for s in speaks(scene)]
    assert texts[0] == "You: " + QUESTION and texts[-1].startswith("Finance says: Juniper")
    assert [s["log"] for s in speaks(scene)][2] == ANSWER
    assert scene["steps"][0]["do"] == "speak"  # the question opens the scene


def test_the_live_text_route_carries_them_too_and_the_whole_scene(world):
    client, trace_id = world
    scene = client.get(f"/api/stage/live/text/{trace_id}").get_json()
    assert len(speaks(scene)) == 4 and scene["state"] == "finished"
    assert any(s["do"] == "work" or s["do"] == "say" for s in scene["steps"])
    assert [s["n"] for s in scene["steps"]] == list(range(len(scene["steps"])))
    tail = client.get(f"/api/stage/live/text/{trace_id}?after={len(scene['steps']) - 1}").get_json()
    assert [s["n"] for s in tail["steps"]] == [len(scene["steps"]) - 1]


def test_a_prefix_finds_the_run_on_both_text_routes(world):
    client, trace_id = world
    assert client.get(f"/api/stage/text/{trace_id[:6]}").status_code == 200
    assert client.get(f"/api/stage/live/text/{trace_id[:6]}").status_code == 200


@pytest.mark.parametrize("url", ["/api/stage/text/t_abc", "/api/stage/live/text/t_abc"])
def test_the_text_routes_are_refused_with_the_switch_off(world_off, url):
    client, trace_id = world_off
    assert client.get(url.replace("t_abc", trace_id)).status_code == 403


@pytest.mark.parametrize("url", ["/api/stage/text/t_abc", "/api/stage/live/text/t_abc"])
def test_the_text_routes_refuse_other_machines_and_never_write(world, url):
    client, trace_id = world
    url = url.replace("t_abc", trace_id)
    assert client.get(url, environ_overrides={"REMOTE_ADDR": "192.168.1.20"}).status_code == 403
    assert client.get(url, headers={"Host": "evil.example"}).status_code == 403
    assert client.post(url).status_code == 405 and client.delete(url).status_code == 405


@pytest.mark.parametrize("url", ["/api/stage/text/t_abc", "/api/stage/live/text/t_abc"])
def test_the_json_text_routes_keep_the_strict_policy(world, url):
    client, trace_id = world
    csp = client.get(url.replace("t_abc", trace_id)).headers["Content-Security-Policy"]
    assert "script-src" not in csp and "connect-src" not in csp and "img-src" not in csp


@pytest.mark.parametrize(
    "bad",
    ["nope", "..", "%2e%2e", "..%2Ftraces", "a%2Fb", "..%5Cx", "C%3A%5CWindows", "x" * 500, "%00"],
)
def test_an_unsafe_or_unknown_id_is_a_404_on_the_text_routes(world, bad):
    client, _ = world
    for base in ("/api/stage/text/", "/api/stage/live/text/"):
        assert client.get(base + bad).status_code == 404
    # the live route never echoes what it was given
    assert "Windows" not in client.get("/api/stage/live/text/" + bad).get_data(as_text=True)


def test_a_run_with_no_transcript_is_a_text_scene_without_bubbles(tmp_path):
    from test_alerts import model_call, request
    from test_web import record

    record(tmp_path, [request(), model_call(n=2)])
    client = create_app(deployment(tmp_path)).test_client()
    scene = client.get("/api/stage/text/t1").get_json()
    assert speaks(scene) == [] and scene["steps"][0]["text"] == "New request"


# --- everything else stays text-free -----------------------------------------------------------

OPEN_URLS = [
    "/",
    "/api/overview",
    "/traces",
    "/api/traces",
    "/stage",
    "/proposals",
    "/api/stage/live",
    "/stage-assets/stage-map.json",
]


@pytest.mark.parametrize("url", OPEN_URLS)
def test_open_routes_never_carry_the_text_even_when_a_transcript_exists(world, url):
    client, _ = world
    body = client.get(url).get_data(as_text=True)
    assert "Juniper" not in body and "4411" not in body and "1,500" not in body


@pytest.mark.parametrize(
    "template", ["/traces/{id}", "/api/traces/{id}", "/api/stage/{id}", "/api/stage/live/{id}"]
)
def test_open_routes_for_one_run_never_carry_the_text(world, template):
    client, trace_id = world
    resp = client.get(template.format(id=trace_id))
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Juniper" not in body and "4411" not in body and "1,500" not in body


def test_open_scene_steps_still_use_plain_tool_names_and_new_request(world):
    client, trace_id = world
    scene = client.get(f"/api/stage/{trace_id}").get_json()
    assert speaks(scene) == [] and scene["steps"][0]["text"] == "New request"


# --- the pages pick the right routes -----------------------------------------------------------


def test_with_the_switch_on_the_pages_use_the_text_routes_and_have_a_log(world):
    client, trace_id = world
    replay = client.get(f"/stage/{trace_id}").get_data(as_text=True)
    live = client.get("/stage/live").get_data(as_text=True)
    assert f'data-scene-url="/api/stage/text/{trace_id}"' in replay
    assert 'data-live-run-url="/api/stage/live/text/"' in live
    for html in (replay, live):
        assert 'id="stage-log"' in html and 'data-text="1"' in html


def test_with_the_switch_off_the_pages_use_the_open_routes_and_have_no_log(world_off):
    client, trace_id = world_off
    replay = client.get(f"/stage/{trace_id}").get_data(as_text=True)
    live = client.get("/stage/live").get_data(as_text=True)
    assert f'data-scene-url="/api/stage/{trace_id}"' in replay
    assert 'data-live-run-url="/api/stage/live/"' in live
    for html in (replay, live):
        assert 'id="stage-log"' not in html and "data-text" not in html


def test_the_pages_themselves_hold_no_record_text_and_no_inline_script(world):
    client, trace_id = world
    for url in (f"/stage/{trace_id}", "/stage/live"):
        html = client.get(url).get_data(as_text=True)
        assert "Juniper" not in html and "4411" not in html
        assert not re.search(r"<script(?![^>]*\bsrc=)", html)
        assert not re.search(r"on(click|load|error)=", html)


# --- planted text ------------------------------------------------------------------------------


def test_planted_text_reaches_only_the_text_routes(tmp_path):
    trace_dir = tmp_path / "traces"
    tracer = Tracer(
        JsonlSink(trace_dir),
        prices=PriceTable.load(),
        observers=[StageEmitter(live_dir(trace_dir), text_directory=transcripts_dir(trace_dir))],
    )
    with tracer.span("request", "desk", "ask:1", stage_text=f"question {SECRET}") as top:
        top.stage_answer = f"answer {SECRET}"
    client = create_app(deployment(tmp_path)).test_client()
    tid = top.trace_id
    text = client.get(f"/api/stage/live/text/{tid}").get_data(as_text=True)
    assert "Juniper" in text and "4411" in text
    for url in (f"/api/stage/live/{tid}", f"/api/stage/{tid}", "/api/stage/live", f"/stage/{tid}"):
        body = client.get(url).get_data(as_text=True)
        assert "Juniper" not in body and "4411" not in body, url
