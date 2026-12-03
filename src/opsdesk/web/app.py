"""The dashboard app: pages over the trace files, read-only except asking the desk (``/ask``,
off unless the deployment switches it on) and logging in from another device. Start it with
``opsdesk serve``."""

from __future__ import annotations

import hmac
import json
from collections.abc import Callable
from dataclasses import asdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from flask import (
    Flask,
    abort,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)

from opsdesk import notify
from opsdesk.alerts import evaluate
from opsdesk.config import Config, ConfigError
from opsdesk.proposals import ProposalStore, proposal_statuses
from opsdesk.render import money
from opsdesk.timeutil import local_day, local_stamp, today_in, zone_name
from opsdesk.tracing.sinks import read_events
from opsdesk.tracing.stage_live import live_dir, read_say, transcripts_dir
from opsdesk.tracing.view import resolve_trace_id
from opsdesk.web import access
from opsdesk.web.ask import AskDesk, in_thread, question_problem, spent_today
from opsdesk.web.auth import AuthFileError, LoginLimiter, User, UsersFile, read_secret
from opsdesk.web.data import overview, proposal_rows, trace_detail, trace_rows
from opsdesk.web.stage import build_scene, live_runs, live_update
from opsdesk.web.stage_stats import roster_from_config

STAGE_ASSETS = Path(__file__).parent / "static" / "stage"
# Set here, not guessed from the OS: on Windows a script can come back as text/plain, which
# `nosniff` then refuses to run.
STAGE_ASSET_TYPES = {
    ".js": "text/javascript",
    ".json": "application/json",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
}

DEFAULT_LIMIT = 50
MAX_LIMIT = 500
RECENT_ALERTS = 20


def _limit(raw: str | None) -> int:
    try:
        return max(1, min(int(raw), MAX_LIMIT)) if raw else DEFAULT_LIMIT
    except ValueError:
        return DEFAULT_LIMIT


def _ms(value: float | None) -> str:
    if value is None:
        return "-"
    return f"{value / 1000:.1f} s" if value >= 1000 else f"{value:.0f} ms"


def _pretty(value: Any) -> str:
    return json.dumps(value, indent=1, ensure_ascii=False, default=str)


def safe_next(value: str | None) -> str:
    """Where to go after the login: a path on this dashboard, never another site."""
    if (
        not value
        or not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or any(ord(c) < 32 for c in value)
    ):
        return "/"
    return value


def _default_agent(config: Config) -> Any:
    from opsdesk.app import build_agent, make_llm  # imported here: only asking needs the SDK

    return build_agent(config, llm=None if config.agents else make_llm(config))


def create_app(
    config: Config,
    *,
    today: Callable[[], date] | None = None,
    agent_factory: Callable[[], Any] | None = None,
    start: Callable[[Callable[[], None]], None] | None = None,
) -> Flask:
    """``today``, ``agent_factory`` and ``start`` are for tests: by default the current day in
    the configured zone, the deployment's own agent (built on the first question), and a
    background thread per question."""
    tz = config.tz
    today = today or (lambda: today_in(tz))
    app = Flask(__name__, static_folder=None)
    app.jinja_env.filters.update(
        ms=_ms,
        num=lambda n: f"{n or 0:,}",
        pretty=_pretty,
        local=lambda ts: local_stamp(ts, tz),
        money=money,
    )
    app.jinja_env.globals["tz_name"] = zone_name(tz)
    users = UsersFile(config.web.users_file)
    limiter = LoginLimiter()
    if config.web.remote_hosts:
        secret = read_secret(config.web.secret_file)
        if secret is None:
            raise ConfigError(
                "web.remote_hosts is set but there is no session secret yet: run "
                "`opsdesk web add-user <name> --config ...` first"
            )
        app.secret_key = secret
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,  # scripts cannot read it
        SESSION_COOKIE_SECURE=True,  # sent over HTTPS only (remote access is always HTTPS)
        SESSION_COOKIE_SAMESITE="Strict",  # never sent with a request another site starts
        SESSION_REFRESH_EACH_REQUEST=False,  # a login lasts from when it was made
        PERMANENT_SESSION_LIFETIME=timedelta(days=config.web.session_days),
    )

    def current_user() -> User | None:
        name, stamp = session.get("user"), session.get("stamp")
        if not isinstance(name, str) or not isinstance(stamp, str):
            return None
        try:
            user = users.user(name)
        except AuthFileError:
            return None
        if user is None or not hmac.compare_digest(user.stamp, stamp):
            return None  # removed, or the password changed since this login
        return user

    access.install(
        app,
        sensitive_enabled=lambda: config.stage.text,
        operate_enabled=lambda: config.web.ask,
        remote_hosts=config.web.remote_hosts,
        allow_local=config.web.allow_local,
        current_user=current_user,
    )
    desk = AskDesk(
        agent_factory or (lambda: _default_agent(config)), config.proposals_dir, start or in_thread
    )

    # --- login (M3 slice 2): only on the remote host names ------------------------------------

    @app.get("/login")
    @access.page(tier="login", policy="form")
    def login_page():
        if current_user():
            return redirect("/")
        nxt = safe_next(request.args.get("next"))
        return render_template("login.html", token=desk.token, next=nxt, message=None, name="")

    @app.post("/login")
    @access.page(tier="login", policy="form")
    def login_submit():
        if not access.same_origin() or not desk.token_ok(request.form.get("csrf", "")):
            abort(403)
        name = request.form.get("name", "").strip().lower()
        password = request.form.get("password", "")
        nxt = safe_next(request.form.get("next"))

        def refuse(code: int, message: str):
            page = render_template(
                "login.html", token=desk.token, next=nxt, message=message, name=name
            )
            return page, code

        if limiter.locked(name):
            return refuse(429, "too many attempts: try again in 15 minutes")
        try:
            user = users.check(name, password)
        except AuthFileError:
            return refuse(503, "the accounts file cannot be read; see the server's terminal")
        if user is None:
            limiter.failed(name)
            return refuse(401, "wrong name or password")
        limiter.succeeded(name)
        session.clear()
        session.permanent = True
        session["user"], session["stamp"] = user.name, user.stamp
        return redirect(nxt, code=303)

    @app.get("/logout")
    @access.page(policy="form")
    def logout_page():
        return render_template("logout.html", token=desk.token)

    @app.post("/logout")
    @access.page(tier="login", policy="form")
    def logout_submit():
        if not access.same_origin() or not desk.token_ok(request.form.get("csrf", "")):
            abort(403)
        session.clear()
        return redirect(url_for("login_page"), code=303)

    def proposals() -> tuple[list[dict[str, Any]], bool]:
        """Proposal metadata rows, and whether some proposal file could not be read."""
        try:
            found = ProposalStore(config.proposals_dir).list()
        except ValueError:  # a damaged proposal file must not take the whole dashboard down
            return [], True
        return proposal_rows(found, proposal_statuses(found, config.data_dir)), False

    def overview_data() -> dict[str, Any]:
        events = read_events(config.trace.dir)
        data = overview(events, today(), tz=tz)
        since = data["days"][0]["day"]
        alerts = [a for a in evaluate(events, config.alerts, tz) if local_day(a.ts, tz) >= since]
        unsent = {a.key for a in notify.new_alerts(alerts, config.alerts.state_file)}
        data["alerts"] = [{**asdict(a), "sent": a.key not in unsent} for a in reversed(alerts)][
            :RECENT_ALERTS
        ]
        rows, unreadable = proposals()
        data["proposals"] = {
            "total": len(rows),
            "pending": sum(1 for r in rows if r["status"].startswith("pending")),
        }
        data["proposals_unreadable"] = unreadable
        runs = live_runs(live_dir(config.trace.dir))
        data["live_running"] = sum(1 for r in runs if r["state"] == "running")
        limit = config.alerts.max_daily_cost_usd
        data["daily_limit_usd"] = f"{limit:.2f}" if limit is not None else None
        return data

    @app.get("/")
    @access.page()
    def home():
        return render_template("overview.html", **overview_data())

    @app.get("/api/overview")
    @access.page()
    def api_overview():
        return jsonify(overview_data())

    @app.get("/proposals")
    @access.page()
    def proposals_page():
        rows, unreadable = proposals()
        return render_template("proposals.html", rows=rows, unreadable=unreadable)

    @app.get("/api/proposals")
    @access.page()
    def api_proposals():
        return jsonify(proposals()[0])

    @app.get("/traces")
    @access.page()
    def traces():
        rows = trace_rows(read_events(config.trace.dir), _limit(request.args.get("limit")))
        return render_template("traces.html", rows=rows)

    @app.get("/traces/<prefix>")
    @access.page()
    def trace(prefix: str):
        try:
            detail = trace_detail(read_events(config.trace.dir), prefix)
        except LookupError as exc:
            return render_template("error.html", message=str(exc)), 404
        return render_template("trace.html", **detail)

    @app.get("/api/traces")
    @access.page()
    def api_traces():
        rows = trace_rows(read_events(config.trace.dir), _limit(request.args.get("limit")))
        return jsonify(rows)

    @app.get("/api/traces/<prefix>")
    @access.page()
    def api_trace(prefix: str):
        try:
            return jsonify(trace_detail(read_events(config.trace.dir), prefix))
        except LookupError as exc:
            return jsonify(error=str(exc)), 404

    # --- the replay stage ---------------------------------------------------------------------

    def with_roster(scene: dict[str, Any]) -> dict[str, Any]:
        """What each agent is configured to be (identifiers and numbers from the config only)."""
        return {**scene, "roster": roster_from_config(config, config.policy)}

    @app.get("/stage")
    @access.page()
    def stage_list():
        rows = trace_rows(read_events(config.trace.dir), _limit(request.args.get("limit")))
        return render_template("stage_list.html", rows=rows, text=config.stage.text)

    @app.get("/stage/live")
    @access.page(policy="stage")
    def stage_live_page():
        return render_template("stage.html", live=True, text=config.stage.text)

    @app.get("/stage/<prefix>")
    @access.page(policy="stage")
    def stage_page(prefix: str):
        try:
            scene = build_scene(read_events(config.trace.dir), prefix)
        except LookupError as exc:
            return render_template("error.html", message=str(exc)), 404
        return render_template(
            "stage.html",
            trace_id=scene["trace_id"],
            summary=scene["summary"],
            text=config.stage.text,
        )

    @app.get("/api/stage/<prefix>")
    @access.page()
    def api_stage(prefix: str):
        try:
            return jsonify(with_roster(build_scene(read_events(config.trace.dir), prefix)))
        except LookupError as exc:
            return jsonify(error=str(exc)), 404

    @app.get("/api/stage/text/<prefix>")
    @access.page(tier="sensitive")
    def api_stage_text(prefix: str):
        """The replay scene WITH record text (speak steps). Only while ``stage.text`` is on."""
        events = read_events(config.trace.dir)
        try:
            trace_id = resolve_trace_id(events, prefix)
            says = read_say(transcripts_dir(config.trace.dir), trace_id)
            return jsonify(with_roster(build_scene(events, trace_id, says=says)))
        except LookupError as exc:
            return jsonify(error=str(exc)), 404

    @app.get("/api/stage/live/text/<prefix>")
    @access.page(tier="sensitive")
    def api_stage_live_text(prefix: str):
        """The live scene WITH record text (speak steps). Only while ``stage.text`` is on."""
        try:
            after = int(request.args.get("after", "0"))
        except ValueError:
            after = 0
        try:
            return jsonify(
                with_roster(
                    live_update(
                        live_dir(config.trace.dir),
                        prefix,
                        after,
                        text_directory=transcripts_dir(config.trace.dir),
                    )
                )
            )
        except LookupError as exc:
            return jsonify(error=str(exc)), 404

    @app.get("/api/stage/live")
    @access.page()
    def api_stage_live():
        return jsonify(runs=live_runs(live_dir(config.trace.dir)))

    @app.get("/api/stage/live/<prefix>")
    @access.page()
    def api_stage_live_run(prefix: str):
        try:
            after = int(request.args.get("after", "0"))
        except ValueError:
            after = 0
        try:
            return jsonify(with_roster(live_update(live_dir(config.trace.dir), prefix, after)))
        except LookupError as exc:
            return jsonify(error=str(exc)), 404

    @app.get("/stage-assets/<path:filename>")
    @access.page()
    def stage_assets(filename: str):
        mimetype = STAGE_ASSET_TYPES.get(Path(filename).suffix.lower())
        if mimetype is None:  # only script, data and image files; never html, svg or anything else
            abort(404)
        return send_from_directory(STAGE_ASSETS, filename, mimetype=mimetype)

    # --- asking the desk (M3 slice 1): the one route that acts --------------------------------

    def ask_status() -> dict[str, Any]:
        spent, unknown = spent_today(read_events(config.trace.dir), today(), tz)
        return {
            "enabled": config.web.ask,
            "spent": spent,
            "unknown": unknown,
            "cap": config.web.ask_daily_max_usd,
            "running": desk.running(),
            "token": desk.token,
        }

    @app.get("/ask")
    @access.page(policy="form")
    def ask_page():
        return render_template("ask.html", **ask_status(), message=None, question="")

    @app.post("/ask")
    @access.page(tier="operate", policy="form")
    def ask_submit():
        if not desk.token_ok(request.form.get("csrf", "")):
            abort(403)  # not sent by a page this server rendered
        question = request.form.get("question", "")
        status = ask_status()

        def refuse(code: int, message: str):
            return render_template("ask.html", **status, message=message, question=question), code

        if problem := question_problem(question):
            return refuse(400, problem)
        if status["unknown"]:
            return refuse(
                429,
                "a cost today could not be priced, so the daily limit cannot be enforced: "
                "asking from the browser is off until tomorrow",
            )
        if status["spent"] >= status["cap"]:
            return refuse(429, f"today's spend has reached the daily limit of ${status['cap']:.2f}")
        run = desk.submit(question.strip())
        if run is None:
            return refuse(409, "a question is already running: wait for it to finish")
        return redirect(url_for("ask_run", run_id=run.id), code=303)

    @app.get("/ask/<run_id>")
    @access.page(tier="sensitive")  # the question and the answer are record text
    def ask_run(run_id: str):
        run = desk.get(run_id)
        if run is None:
            abort(404)
        return render_template("ask_run.html", run=run)

    return app
