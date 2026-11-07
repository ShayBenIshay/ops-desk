"""The replay stage's pages: picker, stage page, scene JSON and the assets route.

What these tests guard: the stage page (and only it) may run our own script and load our own
images; every other page keeps the strict policy; the assets route serves a fixed folder and
nothing else; the scene JSON carries no recorded text; the gate covers the new routes.
"""

import re

import pytest

from opsdesk.config import load_config
from opsdesk.web.app import create_app
from test_alerts import DAY, SECRET, denial, model_call, request, tool_call
from test_web import record, write_config


@pytest.fixture()
def tmp_deployment(tmp_path):
    return tmp_path, load_config(write_config(tmp_path))


@pytest.fixture()
def client(tmp_deployment):
    tmp_path, config = tmp_deployment
    record(
        tmp_path,
        [
            request(name=SECRET, args={"question": SECRET}, ts=f"{DAY}T09:00:00.000Z"),
            model_call(cost="0.0123"),
            tool_call(args={"client": SECRET}, error=SECRET, meta={"note": SECRET}),
            request("t2", ts=f"{DAY}T11:00:00.000Z", name="ask:bbbb", outcome="error"),
            tool_call("t2", n=3, outcome="denied"),
            denial("t2", n=4, rule="no-agent-receipts", parent="t2-t3"),
        ],
    )
    return create_app(config).test_client()


# --- picker ------------------------------------------------------------------------------------


def test_the_picker_lists_traces_newest_first_and_links_to_the_stage(client):
    resp = client.get("/stage")
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert html.index("/stage/t2") < html.index("/stage/t1")


def test_the_picker_never_shows_the_request_name(client):
    assert SECRET not in client.get("/stage").get_data(as_text=True)


def test_an_empty_trace_folder_is_a_normal_picker(tmp_deployment):
    _, config = tmp_deployment
    resp = create_app(config).test_client().get("/stage")
    assert resp.status_code == 200 and "No traces yet" in resp.get_data(as_text=True)


# --- stage page and its policy -----------------------------------------------------------------


def test_the_stage_page_points_at_its_scene_and_script(client):
    html = client.get("/stage/t1").get_data(as_text=True)
    # text is on by default, so the page asks for the scene that carries the conversation
    assert 'data-scene-url="/api/stage/text/t1"' in html
    assert 'data-map-url="/stage-assets/stage-map.json"' in html
    # the logic file loads before the renderer that uses it
    core, art = "/stage-assets/stage-core.js", "/stage-assets/stage-art.js"
    assert html.index(core) < html.index("/stage-assets/stage.js")
    assert html.index(art) < html.index("/stage-assets/stage.js")


def test_the_stage_page_has_no_inline_script_and_no_external_host(client):
    html = client.get("/stage/t1").get_data(as_text=True)
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert not re.search(r"on(click|load|error)=", html)
    assert "http://" not in html and "https://" not in html


def test_the_stage_page_may_run_only_our_own_script_and_images(client):
    csp = client.get("/stage/t1").headers["Content-Security-Policy"]
    directives = dict(d.strip().split(" ", 1) for d in csp.split(";") if d.strip())
    assert directives["default-src"] == "'none'"
    assert directives["script-src"] == "'self'"
    assert directives["img-src"] == "'self'"
    assert directives["connect-src"] == "'self'"
    assert "http" not in csp and "data:" not in csp and "*" not in csp
    assert directives["frame-ancestors"] == "'none'"


@pytest.mark.parametrize("url", ["/", "/traces", "/traces/t1", "/proposals", "/api/stage/t1"])
def test_every_other_page_keeps_the_strict_policy(client, url):
    csp = client.get(url).headers["Content-Security-Policy"]
    assert "script-src" not in csp and "img-src" not in csp and "connect-src" not in csp


def test_the_stage_page_for_an_unknown_trace_is_a_404_page(client):
    resp = client.get("/stage/nope")
    assert resp.status_code == 404 and "nope" in resp.get_data(as_text=True)


# --- scene JSON --------------------------------------------------------------------------------


def test_the_scene_json_has_steps_and_a_summary(client):
    data = client.get("/api/stage/t1").get_json()
    assert data["trace_id"] == "t1" and data["steps"][0]["text"] == "New request"
    assert data["summary"]["cost_usd"] == "0.0123"


def test_the_scene_json_carries_no_recorded_text(client):
    body = client.get("/api/stage/t1").get_data(as_text=True)
    assert "Juniper" not in body and "4411" not in body


def test_an_unknown_scene_is_a_json_404(client):
    resp = client.get("/api/stage/nope")
    assert resp.status_code == 404 and "error" in resp.get_json()


# --- assets ------------------------------------------------------------------------------------


def test_the_script_is_served_as_javascript(client):
    resp = client.get("/stage-assets/stage.js")
    assert resp.status_code == 200 and "javascript" in resp.mimetype
    assert resp.headers["X-Content-Type-Options"] == "nosniff"


@pytest.mark.parametrize(
    "url",
    [
        "/stage-assets/missing.js",
        "/stage-assets/..%2Fstage.py",
        "/stage-assets/%2e%2e/app.py",
        "/stage-assets/../../app.py",
        "/stage-assets/sub/../../stage.py",
        "/stage-assets/",
    ],
)
def test_the_assets_route_serves_nothing_outside_its_folder(client, url):
    assert client.get(url).status_code == 404


def test_only_script_data_and_image_types_are_served(client, tmp_path, monkeypatch):
    import opsdesk.web.app as app_module

    folder = tmp_path / "assets"
    folder.mkdir()
    for name in ("a.html", "b.svg", "c.py", "d.png", "e.json", "f.js"):
        (folder / name).write_bytes(b"x")
    monkeypatch.setattr(app_module, "STAGE_ASSETS", folder)
    served = {n: client.get(f"/stage-assets/{n}").status_code for n in ("a.html", "b.svg", "c.py")}
    assert served == {"a.html": 404, "b.svg": 404, "c.py": 404}
    assert [client.get(f"/stage-assets/{n}").status_code for n in ("d.png", "e.json", "f.js")] == [
        200,
        200,
        200,
    ]


# --- the gate ----------------------------------------------------------------------------------


@pytest.mark.parametrize("url", ["/stage", "/stage/t1", "/api/stage/t1", "/stage-assets/stage.js"])
def test_a_non_local_client_or_foreign_host_is_refused(client, url):
    assert client.get(url, environ_overrides={"REMOTE_ADDR": "192.168.1.20"}).status_code == 403
    assert client.get(url, headers={"Host": "evil.example"}).status_code == 403


def test_the_stage_routes_cannot_write(client):
    for url in ("/stage", "/stage/t1", "/api/stage/t1", "/stage-assets/stage.js"):
        assert client.post(url).status_code == 405
