"""The dashboard. Importing this package does not import Flask."""

from __future__ import annotations

from typing import Any

# The only hosts the dashboard may listen on. Another device reaches it through a local HTTPS proxy
# (for example Tailscale serve) on a host name listed in web.remote_hosts, with a login.
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def serve(app: Any, host: str, port: int) -> None:
    """Waitress, a production server, when it is installed (the web extra); else Werkzeug's
    development server, which is fine for this machine alone."""
    try:
        import waitress
    except ImportError:
        from werkzeug.serving import run_simple

        run_simple(host, port, app, use_reloader=False, threaded=True)
        return
    # Threads: the live stage polls while other pages load and a question runs in the background.
    waitress.serve(app, host=host, port=port, threads=8, ident="ops-desk")
