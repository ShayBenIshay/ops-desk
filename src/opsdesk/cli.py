"""Command line entry point: `ask`, `chat`, `trace`, `proposals`, `alerts check` and more."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path

from opsdesk import notify, web
from opsdesk.adapters.yaml_kb import YamlKb
from opsdesk.alerts import Alert, evaluate
from opsdesk.app import build_agent, human_service, make_llm
from opsdesk.chat import ChatSession
from opsdesk.config import Config, ConfigError, load_config
from opsdesk.confirm import ConfirmError, list_expected, propose_confirmation
from opsdesk.doctor import run_doctor
from opsdesk.proposals import ProposalStore
from opsdesk.render import clean_text, footer, model_error_message
from opsdesk.review import find_proposal, list_lines, show_text
from opsdesk.timeutil import local_day, local_stamp, today_in, zone_name
from opsdesk.tracing.sinks import read_events
from opsdesk.tracing.view import list_traces, render_tree, resolve_trace_id


def _cmd_ask(args: argparse.Namespace) -> int:
    config_path = args.config or os.environ.get("OPSDESK_CONFIG")
    if not config_path:
        print("error: pass --config or set OPSDESK_CONFIG", file=sys.stderr)
        return 1
    config = load_config(config_path)
    overrides = {k: v for k, v in (("model", args.model), ("effort", args.effort)) if v}
    if overrides and config.agents is not None:
        print(
            "error: --model/--effort apply to a single agent; set each agent's model under "
            "'agents:' in the config",
            file=sys.stderr,
        )
        return 1
    if overrides:
        config = config.model_copy(update={"agent": config.agent.model_copy(update=overrides)})

    try:
        # A desk builds one model per agent from the config; a single agent gets its one model.
        agent = build_agent(config, llm=None if config.agents else make_llm(config))
        result = agent.run(" ".join(args.question))
    except Exception as exc:
        message = model_error_message(exc)
        if message is None:
            raise
        print(f"error: {message}", file=sys.stderr)
        print("hint: is ANTHROPIC_API_KEY set in this environment?", file=sys.stderr)
        return 1

    if result.status == "ok":
        print(clean_text(result.text))
        print(footer(result), file=sys.stderr)
    else:
        print(f"stopped: {result.status} - {result.detail}", file=sys.stderr)
        print(footer(result), file=sys.stderr)
    if args.trace:
        events = read_events(config.trace.dir, trace_id=result.trace_id)
        print("\n" + render_tree(events), file=sys.stderr)
    if config.alerts.send_after_ask:
        _alert_after_ask(config)
    return 0 if result.status == "ok" else 2


def _cmd_chat(args: argparse.Namespace) -> int:
    from decimal import Decimal, InvalidOperation

    config_path = args.config or os.environ.get("OPSDESK_CONFIG")
    if not config_path:
        print("error: pass --config or set OPSDESK_CONFIG", file=sys.stderr)
        return 1
    try:
        cap = Decimal(args.session_max_cost_usd)
        if not cap.is_finite() or cap <= 0:
            raise InvalidOperation
    except InvalidOperation:
        print("error: --session-max-cost-usd must be a positive number", file=sys.stderr)
        return 1
    config = load_config(config_path)
    try:
        agent = build_agent(config, llm=None if config.agents else make_llm(config))
    except Exception as exc:
        message = model_error_message(exc)
        if message is None:
            raise
        print(f"error: {message}", file=sys.stderr)
        return 1
    session = ChatSession(
        agent,
        trace_dir=config.trace.dir,
        proposals_dir=config.proposals_dir,
        data_dir=config.data_dir,
        session_cap=cap,
        after_answer=(lambda: _alert_after_ask(config)) if config.alerts.send_after_ask else None,
    )
    return session.run()


def _trace_dir(args: argparse.Namespace) -> Path:
    if args.dir:
        return Path(args.dir)
    if args.config:
        return load_config(args.config).trace.dir
    return Path(os.environ.get("OPSDESK_TRACE_DIR", "traces"))


def _cmd_trace_list(args: argparse.Namespace) -> int:
    summaries = list_traces(read_events(_trace_dir(args)), limit=args.limit)
    if not summaries:
        print("no traces found")
        return 0
    for s in summaries:
        print(
            f"{s.trace_id}  {s.ts[:19]}  {s.name[:40]:<40}  {s.outcome or '-':<7}  "
            f"{s.model_calls} model / {s.tool_calls} tool  ${s.cost_usd:.4f}"
        )
    return 0


def _cmd_trace_show(args: argparse.Namespace) -> int:
    events = read_events(_trace_dir(args))
    try:
        trace_id = resolve_trace_id(events, args.trace_id)
    except LookupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(render_tree([e for e in events if e.trace_id == trace_id]))
    return 0


def _proposals_dir(args: argparse.Namespace) -> Path:
    if args.dir:
        return Path(args.dir)
    if args.config:
        return load_config(args.config).proposals_dir
    return Path(os.environ.get("OPSDESK_PROPOSALS_DIR", "proposals"))


def _data_dir(args: argparse.Namespace) -> Path | None:
    """Where the data lives, if known; it only lets us compare, nothing here writes to it."""
    if args.data_dir:
        return Path(args.data_dir)
    if args.config:
        return load_config(args.config).data_dir
    return None


def _cmd_proposals_list(args: argparse.Namespace) -> int:
    lines = list_lines(ProposalStore(_proposals_dir(args)), _data_dir(args))
    print("\n".join(lines) if lines else "no proposals filed")
    return 0


def _cmd_confirm_payment(args: argparse.Namespace) -> int:
    config_path = args.config or os.environ.get("OPSDESK_CONFIG")
    if not config_path:
        print("error: pass --config or set OPSDESK_CONFIG", file=sys.stderr)
        return 1
    config = load_config(config_path)
    kb = YamlKb.from_config(config)
    if args.number is None:
        text = (config.data_dir / "payments.yaml").read_bytes().decode("utf-8")
        expected = list_expected(text)
        if not expected:
            print("no expected payments")
            return 0
        print("Expected payments (not yet recorded as received):")
        for e in expected:
            where = f"{e.client:<22} {e.engagement_id or '-':<28}"
            print(f"  {e.number:>3}  {where} {e.date:<10} {e.amount}")
        print(
            f"\nFile a confirmation:  opsdesk proposals confirm-payment <number> "
            f"[--received YYYY-MM-DD] --config {config_path}"
        )
        return 0
    try:
        p = propose_confirmation(kb, human_service(config), args.number, args.received)
    except ConfirmError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    review = f'opsdesk proposals show {p.id} --config {config_path} --data-dir "{config.data_dir}"'
    print(
        f"Filed proposal {p.id}. Nothing in your data has changed yet.\n"
        f"Review it:  {review}\n"
        "then apply it with the commands that prints, or discard it with "
        f"`opsdesk proposals discard {p.id}`."
    )
    return 0


def _find_proposal(store: ProposalStore, wanted: str):
    """The one proposal whose id starts with ``wanted``; prints the problem and returns None."""
    proposal, problem = find_proposal(store, wanted)
    if problem:
        print(f"error: {problem}", file=sys.stderr)
    return proposal


def _cmd_proposals_discard(args: argparse.Namespace) -> int:
    store = ProposalStore(_proposals_dir(args))
    if (p := _find_proposal(store, args.proposal_id)) is None:
        return 1
    store.discard(p.id)
    print(f"discarded {p.id}. Only the proposal was removed; your data was not touched.")
    return 0


def _cmd_proposals_show(args: argparse.Namespace) -> int:
    store = ProposalStore(_proposals_dir(args))
    if (p := _find_proposal(store, args.proposal_id)) is None:
        return 1
    print(show_text(store, p, _data_dir(args)))
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    config_path = args.config or os.environ.get("OPSDESK_CONFIG")
    if not config_path:
        print("error: pass --config or set OPSDESK_CONFIG", file=sys.stderr)
        return 1
    lines, ok = run_doctor(load_config(config_path))
    print("\n".join(lines))
    return 0 if ok else 1


def _alerts_since(config: Config, since: str) -> list[Alert]:
    """Alerts on or after the local day ``since`` (days follow the config's time zone)."""
    events = read_events(config.trace.dir)
    context = notify.build_context(config, events)  # None when stage.text is off
    alerts = evaluate(events, config.alerts, config.tz, context)
    return [a for a in alerts if local_day(a.ts, config.tz) >= since]


def _deliver(config: Config, alerts: list[Alert], *, dry_run: bool = False) -> notify.SendResult:
    """Send the alerts not sent before. Raises NotifyError if Telegram is not set up."""
    state = config.alerts.state_file
    notifier = None
    if not dry_run and notify.new_alerts(alerts, state):  # nothing new: no settings needed
        notifier = notify.telegram_from_env()
    today = today_in(config.tz)
    return notify.send_new(alerts, notifier, state, today, dry_run=dry_run, tz=config.tz)


def _alert_after_ask(config: Config) -> None:
    """Opt-in (``alerts.send_after_ask``). A failure here is a warning, never a failed ask."""
    try:
        today = today_in(config.tz).isoformat()
        error = _deliver(config, _alerts_since(config, today)).error
    except notify.NotifyError as exc:  # Telegram is not set up
        error = str(exc)
    if error:
        print(f"warning: alert not sent ({error})", file=sys.stderr)


def _cmd_alerts_check(args: argparse.Namespace) -> int:
    config_path = args.config or os.environ.get("OPSDESK_CONFIG")
    if not config_path:
        print("error: pass --config or set OPSDESK_CONFIG", file=sys.stderr)
        return 1
    config = load_config(config_path)
    since = args.since or (today_in(config.tz) - timedelta(days=args.days)).isoformat()
    alerts = _alerts_since(config, since)
    if not alerts:
        print(f"no alerts since {since}")
        return 0
    for a in alerts:
        trace = f"  trace {a.trace_id[:8]}" if a.trace_id else ""
        print(f"{local_stamp(a.ts, config.tz)}  {a.kind:<12}  {a.agent:<9}  {a.message}{trace}")
    print(f"{len(alerts)} alert(s) since {since} ({zone_name(config.tz)})")
    if args.send or args.dry_run:
        try:
            result = _deliver(config, alerts, dry_run=args.dry_run)
        except notify.NotifyError as exc:
            print(f"error: alerts not sent ({exc})", file=sys.stderr)
            return 1
        if args.dry_run:
            print(f"would send {len(result.pending)} new alert(s); nothing sent")
        elif result.error:
            print(f"error: alerts not sent ({result.error})", file=sys.stderr)
            return 1
        else:
            print(f"sent {len(result.sent)} new alert(s)")
    return 2


def _cmd_serve(args: argparse.Namespace) -> int:
    config_path = args.config or os.environ.get("OPSDESK_CONFIG")
    if not config_path:
        print("error: pass --config or set OPSDESK_CONFIG", file=sys.stderr)
        return 1
    if args.host not in web.LOOPBACK_HOSTS:
        print(
            f"error: refusing to listen on {args.host}: the dashboard listens on this machine "
            "only (127.0.0.1); another device reaches it through a local HTTPS proxy with a "
            "login (web.remote_hosts, see deploy/DEPLOY.md)",
            file=sys.stderr,
        )
        return 1
    try:
        from opsdesk.web.app import create_app  # imported here: Flask is an optional extra
    except ImportError:
        print("error: the dashboard needs Flask: run `uv sync --extra web`", file=sys.stderr)
        return 1
    config = load_config(config_path)
    if config.web.remote_hosts and not _remote_ready(config):
        return 1
    app = create_app(config)
    mode = (
        f"asking is on at /ask, daily limit ${config.web.ask_daily_max_usd:.2f}"
        if config.web.ask
        else "read-only"
    )
    print(f"dashboard on http://{args.host}:{args.port} ({mode}; Ctrl+C stops)")
    if config.web.remote_hosts:
        print(f"remote access: login required on {', '.join(config.web.remote_hosts)}")
    if not config.web.allow_local:
        print("this machine's browser is refused (web.allow_local is off)")
    if config.web.ask and not os.environ.get("ANTHROPIC_API_KEY"):  # set or not; never its value
        print(
            "warning: asking is on but no API key is in this environment; start the server with "
            "`uv run --env-file .env opsdesk serve ...`",
            file=sys.stderr,
        )
    web.serve(app, args.host, args.port)
    return 0


def _remote_ready(config: Config) -> bool:
    """Remote access needs an owner account and a session secret; both files private."""
    from opsdesk.web import auth

    hint = "run `opsdesk web add-user <name> --config ...` first"
    try:
        has_owner = auth.UsersFile(config.web.users_file).has_owner()
        has_secret = auth.read_secret(config.web.secret_file) is not None
    except auth.AuthFileError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return False
    if not (has_owner and has_secret):
        print(
            f"error: remote access needs an owner account and a session secret: {hint}",
            file=sys.stderr,
        )
        return False
    for path in (config.web.users_file, config.web.secret_file):
        if auth.loose_permissions(path):
            print(f"warning: {path} can be read by others: chmod 600 {path}", file=sys.stderr)
    return True


def _cmd_web_add_user(args: argparse.Namespace) -> int:
    from opsdesk.web import auth

    config = _web_config(args)
    if config is None:
        return 1
    first = auth.getpass(f"password for {args.name}: ")
    second = auth.getpass("the same password again: ")
    if first != second:
        print("error: the two passwords differ; nothing was saved", file=sys.stderr)
        return 1
    try:
        auth.UsersFile(config.web.users_file).add(args.name, first)
    except ValueError as exc:  # names the rule or the file, never the password
        print(f"error: {exc}; nothing was saved", file=sys.stderr)
        return 1
    print(f"saved {args.name} (owner) to {config.web.users_file}")
    if auth.read_secret(config.web.secret_file) is None:
        auth.write_secret(config.web.secret_file)
        print(f"created the session secret {config.web.secret_file}")
    print("a running server sees the new password at once; existing logins of this user end")
    return 0


def _cmd_web_users(args: argparse.Namespace) -> int:
    from opsdesk.web import auth

    config = _web_config(args)
    if config is None:
        return 1
    names = auth.UsersFile(config.web.users_file).names()
    for name, role in names:
        print(f"{name}  {role}")
    if not names:
        print("no accounts yet: `opsdesk web add-user <name> --config ...`")
    return 0


def _cmd_web_logout_all(args: argparse.Namespace) -> int:
    from opsdesk.web import auth

    config = _web_config(args)
    if config is None:
        return 1
    auth.write_secret(config.web.secret_file)
    print(
        f"replaced the session secret {config.web.secret_file}: every login ends once the "
        "server restarts (for example `sudo systemctl restart ops-desk`)"
    )
    return 0


def _web_config(args: argparse.Namespace) -> Config | None:
    config_path = args.config or os.environ.get("OPSDESK_CONFIG")
    if not config_path:
        print("error: pass --config or set OPSDESK_CONFIG", file=sys.stderr)
        return None
    return load_config(config_path)


def _is_private(path: Path, platform: str | None = None) -> bool:
    """True if the path is inside a folder named ``private`` (where real-data configs live)."""
    parts = path.resolve().parts
    if (platform or sys.platform) == "darwin" and parts[1:2] == ("private",):
        parts = parts[2:]  # macOS keeps /tmp, /var and /etc in the system folder /private
    return "private" in parts


def _cmd_eval(args: argparse.Namespace) -> int:
    from decimal import Decimal, InvalidOperation

    from opsdesk.evals.cases import CaseError, load_cases
    from opsdesk.evals.report import render_report, succeeded
    from opsdesk.evals.runner import run_suite

    config_path = args.config or os.environ.get("OPSDESK_CONFIG")
    if not config_path:
        print("error: pass --config or set OPSDESK_CONFIG", file=sys.stderr)
        return 1
    config = load_config(config_path)
    if _is_private(Path(config_path)) or _is_private(config.data_dir):
        print(
            "error: eval runs only on synthetic data; this config or its data folder is under "
            "'private'",
            file=sys.stderr,
        )
        return 1
    try:
        cap = Decimal(args.max_cost_usd)
        if cap <= 0:
            raise InvalidOperation
    except InvalidOperation:
        print("error: --max-cost-usd must be a positive number", file=sys.stderr)
        return 1

    if not 0 <= args.step_delay_ms <= 60_000:
        print("error: --step-delay-ms must be between 0 and 60000", file=sys.stderr)
        return 1

    cases_path = Path(args.cases) if args.cases else Path(config_path).resolve().parent / "evals"
    try:
        cases = load_cases(cases_path)
    except CaseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.case:
        unknown = sorted(set(args.case) - {c.id for c in cases})
        if unknown:
            print(f"error: no such case: {', '.join(unknown)}", file=sys.stderr)
            return 1
        cases = [c for c in cases if c.id in args.case]

    live_cases = [c for c in cases if c.mode == "live"]
    if args.live and live_cases:
        print(
            f"live run: {len(live_cases)} case(s) call the real model on the config's data; "
            f"total cost capped at ${cap}",
            file=sys.stderr,
        )
    try:
        results = run_suite(
            cases,
            config,
            live=args.live,
            max_cost_usd=cap,
            step_delay_s=args.step_delay_ms / 1000,
        )
    except ValueError as exc:  # a scripted case names an agent this config does not run
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(render_report(results, {c.id: c.mode for c in cases}, args.show_answers))
    return 0 if succeeded(results) else 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="opsdesk")
    sub = parser.add_subparsers(dest="command", required=True)

    ask = sub.add_parser("ask", help="ask the desk a question")
    ask.add_argument("--config", help="deployment config file (or set $OPSDESK_CONFIG)")
    ask.add_argument("--model", help="override the configured model")
    ask.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
    ask.add_argument("--trace", action="store_true", help="print the trace tree afterwards")
    ask.add_argument("question", nargs="+")
    ask.set_defaults(func=_cmd_ask)

    chat = sub.add_parser(
        "chat",
        help="ask in a loop and review proposals (/help inside; no memory between questions)",
    )
    chat.add_argument("--config", help="deployment config file (or set $OPSDESK_CONFIG)")
    chat.add_argument(
        "--session-max-cost-usd",
        default="2.00",
        help="end the session once this much has been spent (default 2.00)",
    )
    chat.set_defaults(func=_cmd_chat)

    trace = sub.add_parser("trace", help="inspect recorded traces")
    trace_sub = trace.add_subparsers(dest="trace_command", required=True)

    def add_location(p: argparse.ArgumentParser) -> None:
        p.add_argument("--dir", help="trace directory (default: $OPSDESK_TRACE_DIR or ./traces)")
        p.add_argument("--config", help="deployment config file; its trace.dir is used")

    listing = trace_sub.add_parser("list", help="most recent traces")
    add_location(listing)
    listing.add_argument("--limit", type=int, default=20)
    listing.set_defaults(func=_cmd_trace_list)

    show = trace_sub.add_parser("show", help="print one trace as a tree")
    add_location(show)
    show.add_argument("trace_id", help="a trace id or any unique prefix of one")
    show.set_defaults(func=_cmd_trace_show)

    doctor = sub.add_parser(
        "doctor", help="read-only health check of a deployment (counts and ids only)"
    )
    doctor.add_argument("--config", help="deployment config file (or set $OPSDESK_CONFIG)")
    doctor.set_defaults(func=_cmd_doctor)

    alerts = sub.add_parser("alerts", help="check recorded traces against the alert thresholds")
    alerts_sub = alerts.add_subparsers(dest="alerts_command", required=True)
    a_check = alerts_sub.add_parser(
        "check", help="list the alerts that fire (sends nothing; exit 2 if there are any)"
    )
    a_check.add_argument("--config", help="deployment config file (or set $OPSDESK_CONFIG)")
    a_check.add_argument(
        "--since", help="only alerts on or after this date (YYYY-MM-DD, in the config's time zone)"
    )
    a_check.add_argument("--days", type=int, default=7, help="default window when no --since")
    a_check.add_argument(
        "--send", action="store_true", help="also send the alerts not sent before to Telegram"
    )
    a_check.add_argument(
        "--dry-run", action="store_true", help="show what --send would send; send nothing"
    )
    a_check.set_defaults(func=_cmd_alerts_check)

    serve = sub.add_parser(
        "serve", help="start the dashboard (listens on localhost only; needs `uv sync --extra web`)"
    )
    serve.add_argument("--config", help="deployment config file (or set $OPSDESK_CONFIG)")
    serve.add_argument("--host", default="127.0.0.1", help="only localhost addresses are allowed")
    serve.add_argument("--port", type=int, default=8765)
    serve.set_defaults(func=_cmd_serve)

    web_cmd = sub.add_parser("web", help="accounts for reaching the dashboard from another device")
    web_sub = web_cmd.add_subparsers(dest="web_command", required=True)
    add_user = web_sub.add_parser(
        "add-user", help="add an account or change its password (asks twice, never shows it)"
    )
    add_user.add_argument("name", help="1-32 lowercase letters, digits, - or _")
    add_user.add_argument("--config", help="deployment config file (or set $OPSDESK_CONFIG)")
    add_user.set_defaults(func=_cmd_web_add_user)
    users_cmd = web_sub.add_parser("users", help="list the accounts (names and roles only)")
    users_cmd.add_argument("--config", help="deployment config file (or set $OPSDESK_CONFIG)")
    users_cmd.set_defaults(func=_cmd_web_users)
    logout_all = web_sub.add_parser(
        "logout-all", help="replace the session secret, ending every login at the next restart"
    )
    logout_all.add_argument("--config", help="deployment config file (or set $OPSDESK_CONFIG)")
    logout_all.set_defaults(func=_cmd_web_logout_all)

    evals = sub.add_parser(
        "eval",
        help="run eval cases (scripted by default; --live calls the real model and costs money)",
    )
    evals.add_argument("--config", help="deployment config file (or set $OPSDESK_CONFIG)")
    evals.add_argument("--cases", help="case file or folder (default: evals/ beside the config)")
    evals.add_argument("--case", action="append", help="run only this case id (repeatable)")
    evals.add_argument("--live", action="store_true", help="also run the live cases")
    evals.add_argument(
        "--show-answers", action="store_true", help="print the final answer of each failed case"
    )
    evals.add_argument(
        "--max-cost-usd", default="0.50", help="stop running live cases once this is spent"
    )
    evals.add_argument(
        "--step-delay-ms",
        type=int,
        default=0,
        help="wait this long in every scripted model call, so a run can be watched on the live "
        "stage (scripted models only; a real model is slow enough)",
    )
    evals.set_defaults(func=_cmd_eval)

    proposals = sub.add_parser("proposals", help="review changes the agent has proposed")
    proposals_sub = proposals.add_subparsers(dest="proposals_command", required=True)
    # Deliberately no `apply`: the engine never changes the data. The user applies the diff.

    def add_proposals_location(p: argparse.ArgumentParser) -> None:
        p.add_argument("--dir", help="proposals directory (default: $OPSDESK_PROPOSALS_DIR)")
        p.add_argument("--config", help="deployment config file; its proposals_dir is used")
        p.add_argument(
            "--data-dir", help="data folder, to show whether each proposal still applies"
        )

    p_list = proposals_sub.add_parser("list", help="proposals filed so far")
    add_proposals_location(p_list)
    p_list.set_defaults(func=_cmd_proposals_list)

    p_show = proposals_sub.add_parser("show", help="print one proposal and its diff")
    add_proposals_location(p_show)
    p_show.add_argument("proposal_id", help="a proposal id or any unique prefix of one")
    p_show.set_defaults(func=_cmd_proposals_show)

    p_confirm = proposals_sub.add_parser(
        "confirm-payment",
        help="file a proposal that marks an expected payment as received (the user's command; "
        "an agent can never do this)",
    )
    p_confirm.add_argument("number", nargs="?", type=int, help="payment number; omit to list them")
    p_confirm.add_argument("--received", help="date the money arrived: YYYY-MM-DD or YYYY-MM")
    p_confirm.add_argument("--config", help="deployment config file (or set $OPSDESK_CONFIG)")
    p_confirm.set_defaults(func=_cmd_confirm_payment)

    p_discard = proposals_sub.add_parser(
        "discard", help="delete a proposal you do not want (the data is never touched)"
    )
    add_proposals_location(p_discard)
    p_discard.add_argument("proposal_id", help="a proposal id or any unique prefix of one")
    p_discard.set_defaults(func=_cmd_proposals_discard)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # Names and notes may contain non-ASCII text (for example Hebrew); never crash printing it.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as exc:  # names the key and the reason; nothing from the data
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
