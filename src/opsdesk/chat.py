"""`opsdesk chat`: a prompt loop over the same agent `ask` uses.

Each question is independent (no memory between questions) and runs exactly as `ask` does: the
same agent, per-run cost cap and trace. What the loop adds:

* Lines starting with ``/`` are commands typed by the user. They are never sent to the model, and
  nothing the model says is ever read as a command.
* Review commands wrap the proposal store (``/list``, ``/show``, ``/discard``). There is no apply:
  ``/show`` prints the safe ``git apply`` commands for the user to run. ``confirm-payment`` stays
  a separate command.
* A session cost cap, checked before each question.
* Everything printed from the model or from records goes through ``clean_text``.
* No history file: questions can contain client names.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any, TextIO

from opsdesk.proposals import ProposalStore
from opsdesk.render import clean_text, footer, model_error_message, money
from opsdesk.review import find_proposal, list_lines, show_text
from opsdesk.tracing.sinks import read_events
from opsdesk.tracing.view import render_tree, resolve_trace_id

HELP = """\
Type a question and press Enter. Each question is independent (no memory between questions).
Commands (typed by you; never sent to the model):
  /list              proposals filed so far
  /show <id>         one proposal with its diff and the commands to apply it yourself
  /discard <id>      delete a proposal (asks first; your data is never touched)
  /trace [id]        the trace of the last question, or of the given id
  /cost              what this session has spent
  /help              this text
  /quit              leave (Ctrl+C or Ctrl+D at the prompt also leave)
The chat never applies a proposal and never records a payment: use the printed git commands, and
`opsdesk proposals confirm-payment` in a separate terminal for money received."""


class ChatSession:
    def __init__(
        self,
        agent: Any,
        *,
        trace_dir: Path,
        proposals_dir: Path,
        data_dir: Path | None,
        session_cap: Decimal,
        read_line: Callable[[str], str] = input,
        out: TextIO | None = None,
        err: TextIO | None = None,
        after_answer: Callable[[], None] | None = None,
    ) -> None:
        self.agent = agent
        self.trace_dir = trace_dir
        self.store = ProposalStore(proposals_dir)
        self.data_dir = data_dir
        self.session_cap = session_cap
        self.spent = Decimal(0)
        self.cost_unknown = False
        self.last_trace: str | None = None
        self._read = read_line
        self._out = out
        self._err = err
        self._after_answer = after_answer

    # --- output ---------------------------------------------------------------------------

    def _say(self, text: str = "") -> None:
        print(clean_text(text), file=self._out or sys.stdout)

    def _warn(self, text: str) -> None:
        print(clean_text(text), file=self._err or sys.stderr)

    # --- the loop -------------------------------------------------------------------------

    def run(self) -> int:
        cap = self.agent.config.max_cost_usd
        self._say(
            f"ops-desk chat | {self.agent.business_name} | per-question cap "
            f"{'$' + str(cap) if cap is not None else 'none'} | session cap ${self.session_cap}"
        )
        self._say("Questions and the data they touch are sent to the Anthropic API.")
        self._say("Each question is independent (no memory between questions). /help for commands.")
        while True:
            try:
                line = self._read("> ").strip()
            except (EOFError, KeyboardInterrupt):
                self._say()
                break
            if not line:
                continue
            if line.startswith("/"):
                if not self._command(line):
                    break
                continue
            if self.spent >= self.session_cap:
                self._warn(f"session cap ${self.session_cap} reached ({money(self.spent)}); ending")
                break
            self._ask(line)
            if self.cost_unknown:
                self._warn("a cost was unknown, so the session cap cannot be enforced; ending")
                break
        self._say(
            f"session total {money(self.spent)}" + (" (+ unknown)" if self.cost_unknown else "")
        )
        return 0

    def _ask(self, question: str) -> None:
        before = {p.id for p in self.store.list()}
        try:
            result = self.agent.run(question)
        except KeyboardInterrupt:
            self._warn("cancelled (the cost of the unfinished question is not counted)")
            return
        except Exception as exc:
            message = model_error_message(exc)
            if message is None:
                raise  # not a failed model call: a bug, let it surface
            self._warn(f"error: {message}")
            self._warn("hint: is ANTHROPIC_API_KEY set in this environment?")
            return
        self.last_trace = result.trace_id
        if result.cost_usd is None:
            self.cost_unknown = True
        else:
            self.spent += result.cost_usd
        if result.status == "ok":
            self._say(result.text)
        else:
            self._warn(f"stopped: {result.status} - {result.detail}")
        self._warn(footer(result, self.spent))
        for p in self.store.list():
            if p.id not in before:
                self._say(f"filed: {p.id}  {p.file}  {p.tool}   (/show {p.id})")
        if self._after_answer:
            self._after_answer()

    # --- commands -------------------------------------------------------------------------

    def _command(self, line: str) -> bool:
        """Run one slash command. False means leave the chat."""
        name, _, arg = line.partition(" ")
        arg = arg.strip()
        if name in ("/quit", "/exit"):
            return False
        if name == "/help":
            self._say(HELP)
        elif name == "/list":
            lines = list_lines(self.store, self.data_dir)
            self._say("\n".join(lines) if lines else "no proposals filed")
        elif name == "/show":
            if p := self._pick(arg, "/show <id>"):
                self._say(show_text(self.store, p, self.data_dir))
        elif name == "/discard":
            self._discard(arg)
        elif name == "/trace":
            self._trace(arg)
        elif name == "/cost":
            known = "" if not self.cost_unknown else " (some cost unknown)"
            self._say(f"spent {money(self.spent)} of ${self.session_cap}{known}")
        else:
            self._warn(f"unknown command {name.split()[0]!r}; /help lists them")
        return True

    def _pick(self, wanted: str, usage: str):
        if not wanted:
            self._warn(f"usage: {usage}")
            return None
        p, problem = find_proposal(self.store, wanted)
        if problem:
            self._warn(f"error: {problem}")
        return p

    def _discard(self, wanted: str) -> None:
        if not (p := self._pick(wanted, "/discard <id>")):
            return
        try:
            answer = self._read(f"Discard {p.id}? Only the proposal is removed. [y/N] ")
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer.strip().lower() in ("y", "yes"):
            self.store.discard(p.id)
            self._say(
                f"discarded {p.id}. Only the proposal was removed; your data was not touched."
            )
        else:
            self._say("kept")

    def _trace(self, wanted: str) -> None:
        wanted = wanted or self.last_trace or ""
        if not wanted:
            self._warn("no question asked yet; use /trace <id>")
            return
        events = read_events(self.trace_dir)
        try:
            trace_id = resolve_trace_id(events, wanted)
        except LookupError as exc:
            self._warn(f"error: {exc}")
            return
        self._say(render_tree([e for e in events if e.trace_id == trace_id]))
