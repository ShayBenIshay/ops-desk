"""The one gate every page goes through.

Each page is tagged with a tier by ``@page``. ``open`` means "a browser on this machine".
``sensitive`` is for anything that can carry record text (questions, answers, client names,
amounts): today it means the same machine and the ``stage.text`` setting switched on; when a login
exists, that check is added here and nowhere else. ``operate`` is for the routes that act (today
only asking the desk): the same machine, the deployment's switch on, and a request that comes from
this dashboard's own page (``same_origin``); the route adds its own form token on top. A route with
no tier, or a tier nobody defined, is refused, so a page added without thinking about who may see
it is closed by default.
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
    # The strict policy, except that the page's form may post back to this dashboard. No script.
    "form": _STRICT.replace("form-action 'none'", "form-action 'self'"),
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


def same_origin() -> bool:
    """The request was sent by a page of this very dashboard: the browser's Origin header names
    this host, and if the browser says where the request came from (Sec-Fetch-Site), it says
    same-origin. A page on another site, an opaque "null" origin or no Origin at all fail."""
    if request.headers.get("Origin") != f"{request.scheme}://{request.host}":
        return False
    return request.headers.get("Sec-Fetch-Site", "same-origin") == "same-origin"


def install(
    app: Flask,
    sensitive_enabled: Callable[[], bool] = lambda: False,
    operate_enabled: Callable[[], bool] = lambda: False,
) -> None:
    @app.before_request
    def gate() -> None:
        if not _is_local():
            abort(403)
        if request.endpoint is None:  # no such page: let Flask answer 404
            return
        tier = getattr(app.view_functions[request.endpoint], "tier", None)
        if tier == "open":
            return
        if tier == "sensitive" and sensitive_enabled():
            return
        if tier == "operate" and operate_enabled() and same_origin():
            return
        # untagged, an unknown tier, a tier switched off, or an action not from our own page
        abort(403)

    @app.after_request
    def headers(response):  # type: ignore[no-untyped-def]
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        view = app.view_functions.get(request.endpoint or "")
        name = getattr(view, "policy", None)
        response.headers["Content-Security-Policy"] = POLICIES[name] if name else _STRICT
        return response
