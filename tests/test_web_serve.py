"""How the dashboard server is started.

The live stage polls every half second while other pages load, so the server must not handle one
request at a time (a held-open connection would freeze the page). The few handlers that keep state
in memory (a running question, the login limiter) guard it with locks. With the web extra the
server is waitress, a production server; without it, Werkzeug's development server.
"""

import sys
import threading
import time

import pytest

from opsdesk import web


def test_serve_uses_waitress_with_several_threads(monkeypatch):
    import waitress

    seen = {}
    monkeypatch.setattr(waitress, "serve", lambda app, **kwargs: seen.update(app=app, **kwargs))
    web.serve("app", "127.0.0.1", 8765)
    assert (seen["app"], seen["host"], seen["port"]) == ("app", "127.0.0.1", 8765)
    assert seen["threads"] > 1


def test_without_waitress_serve_falls_back_to_a_threaded_server_without_the_reloader(monkeypatch):
    seen = {}

    def fake_run_simple(host, port, app, **kwargs):
        seen.update(host=host, port=port, app=app, **kwargs)

    monkeypatch.setitem(sys.modules, "waitress", None)  # `import waitress` now fails
    monkeypatch.setattr("werkzeug.serving.run_simple", fake_run_simple)
    web.serve("app", "127.0.0.1", 8765)
    assert seen["threaded"] is True
    assert seen["use_reloader"] is False
    assert seen["host"] == "127.0.0.1"


def test_a_slow_request_does_not_block_a_fast_one():
    """Start the real server on a free port with a slow and a fast route."""
    import socket
    import urllib.request

    flask = pytest.importorskip("flask")
    from werkzeug.serving import make_server

    app = flask.Flask(__name__)

    @app.get("/slow")
    def slow():
        time.sleep(1.0)
        return "slow"

    @app.get("/fast")
    def fast():
        return "fast"

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = make_server("127.0.0.1", port, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        slow_thread = threading.Thread(
            target=lambda: urllib.request.urlopen(f"http://127.0.0.1:{port}/slow", timeout=5).read()
        )
        slow_thread.start()
        time.sleep(0.2)
        t0 = time.perf_counter()
        body = urllib.request.urlopen(f"http://127.0.0.1:{port}/fast", timeout=5).read()
        assert body == b"fast"
        assert time.perf_counter() - t0 < 0.8
        slow_thread.join()
    finally:
        server.shutdown()
