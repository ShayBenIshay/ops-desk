"""The human-only path for recording that money was received.

An agent can never mark a payment as received (rule ``no-agent-receipts``): only the user knows
that cash arrived. This module is what the user runs instead. It files an ordinary proposal, a
diff the user reviews and applies, for flipping one *expected* payment to confirmed. It checks
every rule except the agent-only ones, and it still writes nothing to the data folder.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any

import yaml

from opsdesk.adapters.base import DataError
from opsdesk.adapters.yaml_kb import YamlKb
from opsdesk.proposals import Proposal, ProposalError, ProposalService
from opsdesk.yaml_edit import EditError, edit_entry_at

PAYMENTS_FILE = "payments.yaml"
TOOL_NAME = "human:confirm-payment"


class ConfirmError(ValueError):
    """The confirmation cannot be filed. The message is safe to show."""


@dataclass(frozen=True)
class ExpectedPayment:
    number: int  # position in the file, 1-based: stable until the file's entries change
    client: str
    engagement_id: str | None
    date: str
    amount: str


def _entries(text: str) -> list[Any]:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return []
    return data if isinstance(data, list) else []


def list_expected(text: str) -> list[ExpectedPayment]:
    """Every payment recorded as expected but not yet received, numbered by position."""
    found = []
    for number, entry in enumerate(_entries(text), 1):
        if isinstance(entry, dict) and entry.get("confirmed") is False:
            money = entry.get("amount") or {}
            found.append(
                ExpectedPayment(
                    number=number,
                    client=str(entry.get("client_ref")),
                    engagement_id=entry.get("engagement_id"),
                    date=str(entry.get("date")),
                    amount=f"{money.get('amount')} {money.get('currency')}",
                )
            )
    return found


def _received_date(value: str) -> date | str:
    """A full date is written as a date; a month stays a month, like the file's other entries."""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise ConfirmError("the received date must be a real calendar date") from exc
    if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value):
        return value
    raise ConfirmError("the received date must be YYYY-MM-DD or YYYY-MM")


def propose_confirmation(
    kb: YamlKb, service: ProposalService, number: int, received: str | None = None
) -> Proposal:
    """File a proposal that marks payment ``number`` as received (optionally on ``received``)."""
    text = (kb.root / PAYMENTS_FILE).read_bytes().decode("utf-8")
    entries = _entries(text)
    if not 1 <= number <= len(entries):
        raise ConfirmError(f"There is no payment number {number}; the file has {len(entries)}.")
    if number not in {e.number for e in list_expected(text)}:
        raise ConfirmError(f"Payment number {number} is already confirmed.")

    sets: dict[str, Any] = {"confirmed": True}
    if received:
        sets["date"] = _received_date(received)
    try:
        new_text = edit_entry_at(text, number, sets)
        assert new_text is not None  # the number was range-checked above
        kb.validate_text(PAYMENTS_FILE, new_text)
        rationale = f"Confirmed by the user: payment number {number} was received" + (
            f" on {received}." if received else "."
        )
        return service.propose(TOOL_NAME, PAYMENTS_FILE, new_text, rationale)
    except (EditError, DataError, ProposalError) as exc:
        raise ConfirmError(str(exc)) from exc
