"""Command line entry point: `opsdesk ask`, and `trace` / `proposals` with `list|show`."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from opsdesk.adapters.yaml_kb import YamlKb
from opsdesk.app import build_agent, human_service, make_llm
from opsdesk.config import load_config
from opsdesk.confirm import ConfirmError, list_expected, propose_confirmation
from opsdesk.doctor import run_doctor
from opsdesk.proposals import ProposalStore, proposal_statuses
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

    from anthropic import AnthropicError  # imported here: only `ask` needs the SDK

    try:
        # A desk builds one model per agent from the config; a single agent gets its one model.
        agent = build_agent(config, llm=None if config.agents else make_llm(config))
        result = agent.run(" ".join(args.question))
    except (AnthropicError, TypeError) as exc:
        # With no credentials at all the SDK raises a bare TypeError at request time, not an
        # AnthropicError. Match only that message: any other TypeError is a bug and must surface.
        if isinstance(exc, TypeError) and "authentication method" not in str(exc):
            raise
        print(f"error: model call failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        print("hint: is ANTHROPIC_API_KEY set in this environment?", file=sys.stderr)
        return 1

    cost = f"${result.cost_usd:.4f}" if result.cost_usd is not None else "cost unknown"
    footer = (
        f"[trace {result.trace_id} | {result.turns} turns, {result.tool_calls} tool calls | {cost}]"
    )
    if result.status == "ok":
        print(result.text)
        print(footer, file=sys.stderr)
    else:
        print(f"stopped: {result.status} - {result.detail}", file=sys.stderr)
        print(footer, file=sys.stderr)
    if args.trace:
        events = read_events(config.trace.dir, trace_id=result.trace_id)
        print("\n" + render_tree(events), file=sys.stderr)
    return 0 if result.status == "ok" else 2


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
    proposals = ProposalStore(_proposals_dir(args)).list()
    if not proposals:
        print("no proposals filed")
        return 0
    status = proposal_statuses(proposals, _data_dir(args))
    for p in proposals:
        print(
            f"{p.id}  {p.created[:19]}  {p.file:<14}  {status[p.id]:<34}  "
            f"{p.tool}  {p.rationale[:50]}"
        )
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
    matches = [p for p in store.list() if p.id.startswith(wanted)]
    if not matches:
        print(f"error: no proposal matches '{wanted}'", file=sys.stderr)
        return None
    if len(matches) > 1:
        print(f"error: '{wanted}' is ambiguous ({len(matches)} matches)", file=sys.stderr)
        return None
    return matches[0]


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
    status = proposal_statuses(store.list(), _data_dir(args))[p.id]
    print(f"proposal {p.id}  ({p.created})\nfile:      {p.file}\nvia:       {p.tool}")
    print(f"status:    {status}")
    print(f"checked:   {', '.join(p.rules_checked) or 'no rules configured for this file'}")
    print(f"rationale: {p.rationale}\n")
    print(p.diff)
    patch = store.dir / f"{p.id}.patch"
    data = _data_dir(args)
    # core.autocrlf=false: with it on (the Windows default), a plain `git apply` rewrites the
    # whole file's line endings, so apply and undo would not give back the original bytes.
    git = (
        f'git -C "{data}" -c core.autocrlf=false apply'
        if data
        else "git -c core.autocrlf=false apply"
    )
    where = "" if data else " (run it from the data folder)"
    print(
        "NOT applied. The agent cannot change your data; this is a diff for you to review.\n"
        f'Check it first (changes nothing){where}:\n  {git} --check "{patch}"\n'
        f'Apply it:\n  {git} "{patch}"\n'
        f'Undo it:\n  {git} -R "{patch}"'
    )
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    config_path = args.config or os.environ.get("OPSDESK_CONFIG")
    if not config_path:
        print("error: pass --config or set OPSDESK_CONFIG", file=sys.stderr)
        return 1
    lines, ok = run_doctor(load_config(config_path))
    print("\n".join(lines))
    return 0 if ok else 1


def _is_private(path: Path) -> bool:
    return "private" in path.resolve().parts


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
        results = run_suite(cases, config, live=args.live, max_cost_usd=cap)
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
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
