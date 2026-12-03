"""The one gate every page goes through.

Each page is tagged with a tier by ``@page``. ``open`` means "a browser on this machine".
``sensitive`` is for anything that can carry record text (questions, answers, client names,
amounts): today it means the same machine and the ``stage.text`` setting switched on; when a login
exists, that check is added here and nowhere else. ``operate`` is for the routes that act (today
only asking the desk): the same machine, the deployment's switch on, and a request that comes from
this dashboard's own page (``same_origin``); the route adds its own form token on top. A route with
no tier, or a tier nobody defined, is refused, so a page added without thinking about who may see
it is closed by default.

Remote access (M3 slice 2): a request whose Host is one of the deployment's ``remote_hosts``, and
that comes from this machine (the local HTTPS proxy, such as Tailscale serve), needs a login for
every page except the ``login`` tier; without one a page redirects to the login and an API call
gets 401. Acting from there also needs the owner role and an ``https://`` origin. A request that
carries proxy headers but a local Host name is refused: if a proxy ever rewrote the Host, its
requests fail closed instead of passing as "this machine".
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import Any

from flask import Flask, abort, g, redirect, request, url_for

LOCAL_ADDRS = {"127.0.0.1", "::1"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]"}
PROXY_HEADERS = ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP")
PROXY_PREFIXES = ("Tailscale-",)  # Tailscale serve adds Tailscale-User-* identity headers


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


def _proxied() -> bool:
    return any(h in request.headers for h in PROXY_HEADERS) or any(
        name.startswith(PROXY_PREFIXES) for name in request.headers.keys()
    )


def _is_local() -> bool:
    # The Host check stops DNS rebinding: a page on another site can make a browser call
    # localhost, but it cannot make the request carry a localhost Host header for its own name.
    return (
        request.remote_addr in LOCAL_ADDRS
        and _host_name(request.host) in LOCAL_HOSTS
        and not _proxied()
    )


def same_origin() -> bool:
    """The request was sent by a page of this very dashboard: the browser's Origin header names
    this host (over HTTPS when it came in on a remote host name, whatever the local proxy used to
    reach us), and if the browser says where the request came from (Sec-Fetch-Site), it says
    same-origin. A page on another site, an opaque "null" origin or no Origin at all fail."""
    scheme = "https" if g.get("remote") else request.scheme
    if request.headers.get("Origin") != f"{scheme}://{request.host}":
        return False
    return request.headers.get("Sec-Fetch-Site", "same-origin") == "same-origin"


def install(
    app: Flask,
    sensitive_enabled: Callable[[], bool] = lambda: False,
    operate_enabled: Callable[[], bool] = lambda: False,
    *,
    remote_hosts: Collection[str] = (),
    allow_local: bool = True,
    current_user: Callable[[], Any] = lambda: None,
    login_endpoint: str = "login_page",
) -> None:
    remote_names = frozenset(remote_hosts)

    @app.before_request
    def gate() -> Any:
        remote = _host_name(request.host).lower() in remote_names
        if remote:
            if request.remote_addr not in LOCAL_ADDRS:
                abort(403)  # remote requests only ever arrive through the local proxy
        elif not (allow_local and _is_local()):
            abort(403)
        g.remote, g.user = remote, None
        if request.endpoint is None:  # no such page: let Flask answer 404
            return None
        tier = getattr(app.view_functions[request.endpoint], "tier", None)
        if tier == "login":
            if not remote:
                abort(404)  # the login is for the remote host names only
            return None
        if remote:
            g.user = current_user()
            if g.user is None:
                if request.method == "GET" and not request.path.startswith("/api/"):
                    return redirect(url_for(login_endpoint, next=request.full_path.rstrip("?")))
                abort(401)
        if tier == "open":
            return None
        if tier == "sensitive" and sensitive_enabled():
            return None
        if (
            tier == "operate"
            and operate_enabled()
            and same_origin()
            and (not remote or g.user.role == "owner")
        ):
            return None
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
