"""The dashboard app: read-only pages over the trace files. Start it with ``opsdesk serve``."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any

from flask import Flask, abort, jsonify, render_template, request, send_from_directory

from opsdesk import notify
from opsdesk.alerts import evaluate
from opsdesk.config import Config
from opsdesk.proposals import ProposalStore, proposal_statuses
from opsdesk.timeutil import local_day, local_stamp, today_in, zone_name
from opsdesk.tracing.sinks import read_events
from opsdesk.tracing.stage_live import live_dir, read_say, transcripts_dir
from opsdesk.tracing.view import resolve_trace_id
from opsdesk.web import access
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


def create_app(config: Config, *, today: Callable[[], date] | None = None) -> Flask:
    """``today`` is for tests; by default it is the current day in the configured zone."""
    tz = config.tz
    today = today or (lambda: today_in(tz))
    app = Flask(__name__, static_folder=None)
    app.jinja_env.filters.update(
        ms=_ms, num=lambda n: f"{n or 0:,}", pretty=_pretty, local=lambda ts: local_stamp(ts, tz)
    )
    app.jinja_env.globals["tz_name"] = zone_name(tz)
    access.install(app, sensitive_enabled=lambda: config.stage.text)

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

    return app
