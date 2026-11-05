"""Command line entry point: `opsdesk ask` and `opsdesk trace list|show`."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from opsdesk.app import build_agent, make_llm
from opsdesk.config import load_config
from opsdesk.tracing.sinks import read_events
from opsdesk.tracing.view import list_traces, render_tree, resolve_trace_id


def _cmd_ask(args: argparse.Namespace) -> int:
    config_path = args.config or os.environ.get("OPSDESK_CONFIG")
    if not config_path:
        print("error: pass --config or set OPSDESK_CONFIG", file=sys.stderr)
        return 1
    config = load_config(config_path)
    overrides = {k: v for k, v in (("model", args.model), ("effort", args.effort)) if v}
    if overrides:
        config = config.model_copy(update={"agent": config.agent.model_copy(update=overrides)})

    from anthropic import AnthropicError  # imported here: only `ask` needs the SDK

    try:
        agent = build_agent(config, llm=make_llm(config))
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
