"""The read-only dashboard (phase 4c): trace list and trace detail, localhost only.

Traces are shown in full on purpose (the owner chose that). What these tests guard is the access
gate, that nothing can write, and that recorded text is escaped rather than trusted.
"""

import hashlib
from pathlib import Path

import pytest

from opsdesk import cli, web
from opsdesk.config import load_config
from opsdesk.tracing import JsonlSink
from opsdesk.web.app import create_app
from test_alerts import DAY, SECRET, denial, ev, model_call, request, tool_call


def write_config(tmp_path: Path, extra: str = "") -> Path:
    (tmp_path / "data").mkdir(exist_ok=True)
    cfg = tmp_path / "c.yaml"
    cfg.write_text(
        "data_dir: data\nself_entity: {slug: acme, profile: acme.md}\ntrace: {dir: traces}\n"
        + extra,
        encoding="utf-8",
    )
    return cfg


def record(tmp_path: Path, events) -> None:
    sink = JsonlSink(tmp_path / "traces")
    for e in events:
        sink.write(e)


def at(trace: str, hhmm: str, **kw) -> dict:
    return {"trace": trace, "ts": f"{DAY}T{hhmm}:00.000Z", **kw}


@pytest.fixture()
def tmp_deployment(tmp_path):
    cfg = write_config(tmp_path)
    return tmp_path, load_config(cfg)


@pytest.fixture()
def client(tmp_deployment):
    tmp_path, config = tmp_deployment
    record(
        tmp_path,
        [
            # older trace: one model call, one tool call
            request(**{"ts": f"{DAY}T09:00:00.000Z"}, name="ask:aaaa", latency_ms=2500.0),
            model_call(cost="0.0123", input_tokens=1000, output_tokens=200),
            tool_call(args={"client": SECRET}, meta={"result_chars": 120}),
            # newer trace: a denial and a failed model call carrying hostile text
            request("t2", ts=f"{DAY}T11:00:00.000Z", name="ask:bbbb", outcome="error"),
            model_call("t2", cost="0.5", outcome="error", error="<script>alert(1)</script>"),
            tool_call("t2", n=3, outcome="denied"),
            denial("t2", n=4, rule="no-agent-receipts"),
        ],
    )
    return create_app(config).test_client()


def page(client, url="/traces", **kw):
    return client.get(url, **kw)


# --- trace list --------------------------------------------------------------------------------


def test_the_list_shows_newest_first_with_cost_latency_tokens_and_denials(client):
    html = page(client).get_data(as_text=True)
    assert page(client).status_code == 200
    assert html.index("t2") < html.index("t1")  # newest first
    assert "0.0123" in html and "2.5 s" in html and "1,000" in html
    assert "/traces/t2" in html and "/traces/t1" in html
    assert "Denials" in html  # the column; the per-trace counts are checked through the JSON


def test_an_empty_trace_folder_is_a_normal_page(tmp_deployment):
    _, config = tmp_deployment
    resp = create_app(config).test_client().get("/traces")
    assert resp.status_code == 200 and "No traces yet" in resp.get_data(as_text=True)


def test_limit_is_respected_and_clamped(client):
    rows = lambda r: r.get_data(as_text=True).count('href="/traces/t')  # noqa: E731
    assert rows(page(client, "/traces?limit=1")) == 1
    assert rows(page(client, "/traces?limit=0")) == 1  # clamped up, not an error
    assert rows(page(client, "/traces?limit=abc")) == 2  # junk falls back to the default
    assert page(client, "/traces?limit=999999").status_code == 200


def test_the_root_is_the_overview_page(client):
    resp = client.get("/")
    assert resp.status_code == 200 and "Overview" in resp.get_data(as_text=True)


# --- trace detail ------------------------------------------------------------------------------


def test_detail_shows_the_span_tree_in_order_with_arguments(client):
    html = page(client, "/traces/t1").get_data(as_text=True)
    kinds = [html.index(f'data-kind="{k}"') for k in ("request", "model_call", "tool_call")]
    assert kinds == sorted(kinds)
    assert "claude-sonnet-5-5" in html and "list_payments" in html
    assert SECRET in html  # arguments recorded in full mode are shown as recorded
    assert "result_chars" in html


def test_detail_accepts_a_unique_prefix_and_404s_for_unknown_or_ambiguous(client):
    assert page(client, "/traces/t2").status_code == 200
    assert page(client, "/traces/nope").status_code == 404
    assert page(client, "/traces/t").status_code == 404  # matches both t1 and t2


def test_recorded_text_is_escaped_not_executed(client):
    html = page(client, "/traces/t2").get_data(as_text=True)
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_denials_and_their_rule_are_visible_in_the_detail(client):
    html = page(client, "/traces/t2").get_data(as_text=True)
    assert "deny" in html and "no-agent-receipts" in html


def test_a_span_whose_parent_is_missing_is_shown_not_lost(tmp_deployment):
    tmp_path, config = tmp_deployment
    record(tmp_path, [request(), ev(span="orphan", seq=9, parent_span_id="gone", name="stray")])
    html = create_app(config).test_client().get("/traces/t1").get_data(as_text=True)
    assert "stray" in html


# --- JSON --------------------------------------------------------------------------------------


def test_json_list_and_detail_carry_the_same_data(client):
    rows = client.get("/api/traces").get_json()
    assert [r["trace_id"] for r in rows] == ["t2", "t1"]
    assert rows[1]["cost_usd"] == "0.0123"  # money is a string, never a float
    assert rows[0]["denials"] == 1 and rows[1]["denials"] == 0

    detail = client.get("/api/traces/t1").get_json()
    assert detail["summary"]["trace_id"] == "t1"
    assert [(s["kind"], s["depth"]) for s in detail["spans"]] == [
        ("request", 0),
        ("model_call", 1),
        ("tool_call", 1),
    ]
    assert detail["spans"][2]["args"] == {"client": SECRET}


def test_json_404_for_unknown_trace(client):
    resp = client.get("/api/traces/nope")
    assert resp.status_code == 404 and resp.get_json()["error"]


# --- the gate ----------------------------------------------------------------------------------


def all_routes(app):
    for rule in app.url_map.iter_rules():
        if rule.endpoint != "static":
            yield rule.rule.replace("<prefix>", "t1")


def test_a_non_local_client_is_refused_on_every_route(tmp_deployment, client):
    _, config = tmp_deployment
    app = create_app(config)
    routes = list(all_routes(app))
    assert "/traces" in routes and "/api/traces/t1" in routes
    remote = app.test_client()
    for url in routes:
        resp = remote.get(url, environ_overrides={"REMOTE_ADDR": "192.168.1.20"})
        assert resp.status_code == 403, url


def test_a_foreign_host_header_is_refused_even_from_localhost(tmp_deployment):
    # DNS rebinding: a web page on another site can make the browser call localhost.
    _, config = tmp_deployment
    c = create_app(config).test_client()
    assert c.get("/traces", headers={"Host": "evil.example"}).status_code == 403
    assert c.get("/traces", headers={"Host": "localhost:8765"}).status_code == 200
    assert c.get("/traces", headers={"Host": "127.0.0.1:8765"}).status_code == 200


def test_a_page_with_no_access_tier_is_refused_by_default(tmp_deployment):
    _, config = tmp_deployment
    app = create_app(config)

    @app.get("/forgot-to-tag")
    def forgot():
        return "secret"

    assert app.test_client().get("/forgot-to-tag").status_code == 403


def test_every_route_is_read_only(tmp_deployment):
    _, config = tmp_deployment
    for rule in create_app(config).url_map.iter_rules():
        # The routes that act (M3) each have their own tests: asking the desk, and the login.
        acting = {"/ask", "/login", "/logout"}
        allowed = {"GET", "HEAD", "OPTIONS"} | ({"POST"} if rule.rule in acting else set())
        assert rule.methods <= allowed, rule.rule


def test_viewing_never_changes_the_trace_files(tmp_deployment, client):
    tmp_path, _ = tmp_deployment

    def digest():
        return {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (tmp_path / "traces").glob("*")
        }

    before = digest()
    for url in ("/traces", "/traces/t1", "/api/traces", "/api/traces/t2"):
        client.get(url)
    assert digest() == before


def test_responses_are_not_cached_and_carry_safe_headers(client):
    h = page(client).headers
    assert "no-store" in h["Cache-Control"]
    assert h["X-Content-Type-Options"] == "nosniff"
    assert "default-src 'none'" in h["Content-Security-Policy"]
    assert "script-src" not in h["Content-Security-Policy"].replace("default-src", "")


# --- opsdesk serve -----------------------------------------------------------------------------


def test_serve_refuses_to_listen_beyond_localhost(tmp_path, capsys, monkeypatch):
    cfg = write_config(tmp_path)
    started = []
    monkeypatch.setattr(web, "serve", lambda *a, **k: started.append(a))
    for host in ("0.0.0.0", "192.168.1.5", "example.com"):
        code = cli.main(["serve", "--config", str(cfg), "--host", host])
        assert code == 1
    assert started == []
    assert "listens on this machine only" in capsys.readouterr().err


def test_serve_listens_on_localhost_by_default(tmp_path, capsys, monkeypatch):
    cfg = write_config(tmp_path)
    started = []
    monkeypatch.setattr(web, "serve", lambda app, host, port: started.append((host, port)))
    assert cli.main(["serve", "--config", str(cfg)]) == 0
    assert started == [("127.0.0.1", 8765)]
    assert "http://127.0.0.1:8765" in capsys.readouterr().out


# --- local time --------------------------------------------------------------------------------


def test_times_are_shown_in_the_configured_zone_but_the_json_stays_utc(tmp_path):
    config = load_config(write_config(tmp_path, "timezone: Asia/Jerusalem\n"))
    record(tmp_path, [request(ts=f"{DAY}T13:18:12.000Z", name="ask:aaaa"), model_call()])
    c = create_app(config).test_client()
    for url in ("/traces", "/traces/t1"):
        html = c.get(url).get_data(as_text=True)
        assert f"{DAY} 15:18:12" in html and f"{DAY} 13:18" not in html, url
    assert "Asia/Jerusalem" in c.get("/traces").get_data(as_text=True)
    assert c.get("/api/traces").get_json()[0]["ts"] == f"{DAY}T13:18:12.000Z"


def test_the_default_zone_is_utc(tmp_path):
    config = load_config(write_config(tmp_path))
    record(tmp_path, [request(ts=f"{DAY}T13:18:12.000Z"), model_call()])
    html = create_app(config).test_client().get("/traces").get_data(as_text=True)
    assert f"{DAY} 13:18:12" in html and "UTC" in html
