"""Deliver alerts to the owner's phone. Stdlib only; the same approach as BusinessBrain's notifier.

- A message is built only from ``Alert`` fields: the message line (kind, agent, numbers, rule
  names) and, when a context was given, the detail lines (a snippet of the question, a filed
  proposal). Never error text, tool arguments or tool results.
- Every alert is sent once: its key is recorded in a small state file, but only after Telegram
  accepted the message. A failed send records nothing, so the next run retries.
- Failures are reported by kind (``URLError``), never with the exception text: that text can
  contain the request URL, and the bot token is part of it.
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, timedelta, tzinfo
from pathlib import Path
from typing import Any, Protocol

from opsdesk.alerts import Alert, AlertContext
from opsdesk.config import Config
from opsdesk.proposals import ProposalStore
from opsdesk.timeutil import local_hhmm, zone_name
from opsdesk.tracing.events import TraceEvent
from opsdesk.tracing.stage_live import read_say, transcripts_dir

TELEGRAM_LIMIT = 4000  # the API allows 4096; leave room
STATE_KEEP_DAYS = 30
PREFIX = "ops-desk"
DETAIL_LINE = 300  # one detail line, indent included


def build_context(config: Config, events: list[TraceEvent]) -> AlertContext | None:
    """What alert details are built from, or None when the text switch is off."""
    if not config.stage.text:
        return None
    directory = transcripts_dir(config.trace.dir)
    says = {t: read_say(directory, t) for t in {e.trace_id for e in events}}
    try:
        proposals = ProposalStore(config.proposals_dir).list()
    except ValueError:  # a damaged proposal file must not stop the alerts
        proposals = []
    return AlertContext(says={t: s for t, s in says.items() if s}, proposals=proposals)


class NotifyError(Exception):
    """A delivery problem. The text names settings and error kinds, never values."""


class Notifier(Protocol):
    def send(self, text: str) -> None: ...


class TelegramNotifier:
    def __init__(
        self,
        token: str,
        chat_id: str,
        *,
        opener: Callable[..., Any] = urllib.request.urlopen,
        timeout: float = 20,
    ):
        self._token = token
        self._chat_id = chat_id
        self._opener = opener
        self._timeout = timeout

    def send(self, text: str) -> None:
        body = urllib.parse.urlencode({"chat_id": self._chat_id, "text": text}).encode()
        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        try:
            with self._opener(urllib.request.Request(url, body), timeout=self._timeout) as resp:
                status = resp.status
        except Exception as exc:  # network, timeout, HTTP error: report the kind only
            raise NotifyError(f"telegram send failed ({type(exc).__name__})") from None
        if status != 200:
            raise NotifyError(f"telegram send failed (HTTP {status})")


def telegram_from_env(environ: Mapping[str, str] | None = None) -> TelegramNotifier:
    env = os.environ if environ is None else environ
    missing = [n for n in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID") if not env.get(n)]
    if missing:
        raise NotifyError(f"not set: {', '.join(missing)}")
    return TelegramNotifier(env["TELEGRAM_BOT_TOKEN"], env["TELEGRAM_CHAT_ID"])


# --- messages ----------------------------------------------------------------------------------


def _line(a: Alert, tz: tzinfo) -> str:
    agent = f" [{a.agent}]" if a.agent != "-" else ""
    trace = f" (trace {a.trace_id[:8]})" if a.trace_id else ""
    head = f"- {local_hhmm(a.ts, tz)} {a.kind}{agent} {a.message}{trace}"[:500]
    detail = [f"    {line}"[:DETAIL_LINE] for line in a.detail.splitlines() if line.strip()]
    return "\n".join([head, *detail])


def _header(count: int, first: bool, tz: tzinfo) -> str:
    if first:
        s = "s" if count != 1 else ""
        return f"{PREFIX}: {count} alert{s} (times {zone_name(tz)})"
    return f"{PREFIX}: alerts (continued)"


def _chunks(alerts: list[Alert], limit: int, tz: tzinfo) -> list[list[Alert]]:
    chunks: list[list[Alert]] = []
    current: list[Alert] = []
    size = len(_header(len(alerts), True, tz))
    for a in alerts:
        line_len = len(_line(a, tz)) + 1
        if current and size + line_len > limit:
            chunks.append(current)
            current, size = [], len(_header(0, False, tz))
        current.append(a)
        size += line_len
    if current:
        chunks.append(current)
    return chunks


def _render(chunk: list[Alert], total: int, first: bool, tz: tzinfo) -> str:
    return "\n".join([_header(total, first, tz), *(_line(a, tz) for a in chunk)])


def format_messages(
    alerts: list[Alert], limit: int = TELEGRAM_LIMIT, tz: tzinfo = UTC
) -> list[str]:
    chunks = _chunks(alerts, limit, tz)
    return [_render(chunk, len(alerts), i == 0, tz) for i, chunk in enumerate(chunks)]


# --- dedup state -------------------------------------------------------------------------------


def _load_state(path: Path) -> dict[str, str]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in raw.items() if isinstance(v, str)} if isinstance(raw, dict) else {}


def _save_state(path: Path, state: dict[str, str], today: date) -> None:
    cutoff = (today - timedelta(days=STATE_KEEP_DAYS)).isoformat()
    kept = {k: v for k, v in state.items() if v >= cutoff}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(kept, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def new_alerts(alerts: list[Alert], state_path: Path) -> list[Alert]:
    """The alerts whose key has not been sent yet."""
    state = _load_state(state_path)
    return [a for a in alerts if a.key not in state]


@dataclass
class SendResult:
    sent: list[Alert] = field(default_factory=list)
    pending: list[Alert] = field(default_factory=list)  # new, but not sent (dry run or failure)
    error: str | None = None


def send_new(
    alerts: list[Alert],
    notifier: Notifier | None,
    state_path: Path,
    today: date,
    *,
    dry_run: bool = False,
    limit: int = TELEGRAM_LIMIT,
    tz: tzinfo = UTC,
) -> SendResult:
    """Send the alerts not sent before. Each message's alerts are recorded once it is accepted."""
    new = new_alerts(alerts, state_path)
    if not new:
        return SendResult()
    if dry_run or notifier is None:
        return SendResult(pending=new)

    state = _load_state(state_path)
    result = SendResult()
    chunks = _chunks(new, limit, tz)
    for i, chunk in enumerate(chunks):
        try:
            notifier.send(_render(chunk, len(new), i == 0, tz))
        except NotifyError as exc:
            result.error = str(exc)
            result.pending = [a for rest in chunks[i:] for a in rest]
            break
        result.sent += chunk
        for a in chunk:
            state[a.key] = today.isoformat()
        _save_state(state_path, state, today)
    return result
