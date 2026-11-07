"""The one gate every page goes through.

Each page is tagged with a tier by ``@page``. Today only ``open`` exists, and it means "a browser
on this machine". A route with no tier is refused, so a page added without thinking about who may
see it is closed by default. When a login exists, the sensitive tier (client and payment data,
proposal diffs) gets its check here and nowhere else.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from flask import Flask, abort, request

LOCAL_ADDRS = {"127.0.0.1", "::1"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]"}


_STRICT = (
    "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)
# Policies a page can opt into by name. Only our own origin, never inline script or a foreign host.
POLICIES = {
    "stage": (
        "default-src 'none'; script-src 'self'; img-src 'self'; connect-src 'self'; "
        "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}


def page(
    tier: str = "open", policy: str | None = None
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Tag a view with its access tier and, optionally, a named content policy (default: strict)."""
    if policy is not None and policy not in POLICIES:
        raise ValueError(f"unknown content policy '{policy}'")

    def tag(view: Callable[..., Any]) -> Callable[..., Any]:
        view.tier = tier  # type: ignore[attr-defined]
        view.policy = policy  # type: ignore[attr-defined]
        return view

    return tag


def _host_name(host: str) -> str:
    if host.startswith("["):  # [::1]:8765
        return host.split("]")[0] + "]"
    return host.split(":")[0]


def _is_local() -> bool:
    # The Host check stops DNS rebinding: a page on another site can make a browser call
    # localhost, but it cannot make the request carry a localhost Host header for its own name.
    return request.remote_addr in LOCAL_ADDRS and _host_name(request.host) in LOCAL_HOSTS


def install(app: Flask) -> None:
    @app.before_request
    def gate() -> None:
        if not _is_local():
            abort(403)
        if request.endpoint is None:  # no such page: let Flask answer 404
            return
        tier = getattr(app.view_functions[request.endpoint], "tier", None)
        if tier != "open":  # untagged, or a tier that has no login to check yet
            abort(403)

    @app.after_request
    def headers(response):  # type: ignore[no-untyped-def]
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        view = app.view_functions.get(request.endpoint or "")
        name = getattr(view, "policy", None)
        response.headers["Content-Security-Policy"] = POLICIES[name] if name else _STRICT
        return response
