"""Asking the desk from the dashboard (M3 slice 1).

The same agent as `opsdesk chat`, built once and asked one question at a time. Each question is
independent: no memory between questions. Runs are kept in memory (the last few); their traces and
transcripts are written as for any other question, so a restart loses only this page's list.

The route that starts a question is the dashboard's one route that acts. Who may use it is decided
in ``access`` (the ``operate`` tier); this module adds the form token, the input checks, the
one-at-a-time rule and the daily spend figure the route checks.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sys
import threading
import traceback
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, tzinfo
from decimal import Decimal
from pathlib import Path
from typing import Any

from opsdesk.proposals import ProposalStore
from opsdesk.render import clean_text, model_error_message
from opsdesk.timeutil import local_day

MAX_QUESTION = 2000
KEEP_RUNS = 20
RUN_ID = re.compile(r"[0-9a-f]{12}")
KEY_HINT = (
    "is the API key in the server's environment? Start it with "
    "`uv run --env-file .env opsdesk serve --config ...`"
)


@dataclass(frozen=True)
class Filed:
    id: str
    file: str
    tool: str


@dataclass
class AskRun:
    id: str
    question: str
    state: str = "running"  # running | done | stopped | error
    answer: str | None = None
    detail: str | None = None  # why it stopped or failed; never raw exception text from a bug
    cost_usd: Decimal | None = None
    trace_id: str | None = None
    filed: list[Filed] = field(default_factory=list)


def in_thread(job: Callable[[], None]) -> None:
    threading.Thread(target=job, daemon=True, name="opsdesk-ask").start()


class AskDesk:
    """Questions asked from the browser: one at a time, the last KEEP_RUNS kept in memory."""

    def __init__(
        self,
        agent_factory: Callable[[], Any],
        proposals_dir: Path,
        start: Callable[[Callable[[], None]], None] = in_thread,
    ) -> None:
        self._factory = agent_factory
        self._agent: Any = None
        self._store = ProposalStore(proposals_dir)
        self._start = start
        self._lock = threading.Lock()
        self._runs: OrderedDict[str, AskRun] = OrderedDict()
        # The form token: only a page this server rendered carries it. A new one per server start.
        self.token = hmac.new(secrets.token_bytes(32), b"ask", hashlib.sha256).hexdigest()

    def token_ok(self, sent: str) -> bool:
        return hmac.compare_digest(sent.encode(), self.token.encode())

    def running(self) -> AskRun | None:
        return next((r for r in self._runs.values() if r.state == "running"), None)

    def get(self, run_id: str) -> AskRun | None:
        return self._runs.get(run_id) if RUN_ID.fullmatch(run_id) else None

    def submit(self, question: str) -> AskRun | None:
        """Start a question in the background; None if one is already running."""
        with self._lock:
            if self.running():
                return None
            run = AskRun(id=secrets.token_hex(6), question=question)
            self._runs[run.id] = run
            while len(self._runs) > KEEP_RUNS:
                self._runs.popitem(last=False)
        self._start(lambda: self._work(run))
        return run

    def _proposal_ids(self) -> set[str] | None:
        try:
            return {p.id for p in self._store.list()}
        except ValueError:  # a damaged proposal file: the list of filed proposals is unknown
            return None

    def _work(self, run: AskRun) -> None:
        """Ask, then fill in the run. Whatever happens, the run leaves the "running" state."""
        before = self._proposal_ids()
        try:
            if self._agent is None:
                self._agent = self._factory()
            result = self._agent.run(run.question)
        except Exception as exc:
            message = model_error_message(exc)
            if message is None:  # a bug: its text may hold data, so it goes to the terminal only
                traceback.print_exc(file=sys.stderr)
                run.detail = "internal error: the server's terminal has the details"
            else:
                run.detail = f"{clean_text(message)}. Hint: {KEY_HINT}"
            run.state = "error"
            return
        run.trace_id, run.cost_usd = result.trace_id, result.cost_usd
        if result.status == "ok":
            run.answer = clean_text(result.text)
        else:
            run.detail = clean_text(
                f"stopped: {result.status}" + (f" - {result.detail}" if result.detail else "")
            )
        after = self._proposal_ids()
        if before is not None and after is not None:
            new = after - before
            run.filed = [Filed(p.id, p.file, p.tool) for p in self._store.list() if p.id in new]
        run.state = "done" if result.status == "ok" else "stopped"  # last: the page reads it


def spent_today(events: Iterable[Any], today: date, tz: tzinfo) -> tuple[Decimal, bool]:
    """What every model call cost today (the local day), and whether some call that used tokens
    had no price. A call that failed before using any tokens (no key, no network) cost nothing:
    counting it as unknown would let one failure switch asking off for the day."""
    day, total, unknown = today.isoformat(), Decimal(0), False
    for e in events:
        if e.kind != "model_call" or local_day(e.ts, tz) != day:
            continue
        if e.cost_usd is not None:
            total += e.cost_usd
        elif e.input_tokens or e.output_tokens:
            unknown = True
    return total, unknown


def question_problem(text: str) -> str | None:
    """Why the desk should not get this question, or None."""
    if not text.strip():
        return "the question is empty"
    if len(text) > MAX_QUESTION:
        return f"the question is too long (at most {MAX_QUESTION} characters)"
    if text.lstrip().startswith("/"):
        return "commands starting with / work in the terminal chat only"
    return None
