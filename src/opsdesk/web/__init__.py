"""The read-only dashboard (phase 4c). Importing this package does not import Flask."""

from __future__ import annotations

from typing import Any

# The only hosts the dashboard may listen on. There is no login yet, so it stays on this machine.
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def serve(app: Any, host: str, port: int) -> None:
    from werkzeug.serving import run_simple

    # Threaded: the live stage polls while other pages load. Every handler is read-only.
    run_simple(host, port, app, use_reloader=False, threaded=True)
