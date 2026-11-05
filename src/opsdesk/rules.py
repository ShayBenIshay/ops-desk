"""Change-level rules: is this proposed edit to a data file acceptable under the deployment's rules?

A rule sees only the file's text before and after the change, so it judges what would actually
change no matter how the model phrased the request. A rule returns a reason or ``None``; reasons
name rules and counts, never data values.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import yaml

from opsdesk.policy import Policy


@dataclass(frozen=True)
class Violation:
    rule: str
    file: str
    reason: str


class _Unreadable(Exception):
    """New content a structural rule cannot judge; the message is the violation reason."""


def _entries(text: str) -> list[Any]:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise _Unreadable("the new content is not valid YAML") from exc
    if data is None:
        return []
    if not isinstance(data, list):
        raise _Unreadable("the new content must be a YAML list of entries")
    return data


def _confirmed_payments_settled(old: str, new: str) -> str | None:
    remaining = list(_entries(new))
    missing = 0
    for entry in _entries(old):
        if isinstance(entry, dict) and entry.get("confirmed") is True:
            if entry in remaining:
                remaining.remove(entry)
            else:
                missing += 1
    if missing:
        return (
            f"{missing} confirmed payment entr{'y' if missing == 1 else 'ies'} would be changed "
            "or removed; confirmed payments are settled, so correct by appending a new entry"
        )
    return None


def _records_receipt(entry: Any) -> bool:
    """A confirmed entry of positive (or unverifiable) money: it records cash as received."""
    if not isinstance(entry, dict) or entry.get("confirmed") is not True:
        return False
    money = entry.get("amount")
    try:
        amount = Decimal(str(money["amount"]))
    except (TypeError, KeyError, InvalidOperation):
        return True  # cannot show it is not a receipt, so treat it as one
    return amount > 0


def _no_agent_receipts(old: str, new: str) -> str | None:
    """Money received is recorded by the user. An agent may only propose expected entries or
    reversals: no new positive confirmed entry, and no flipping an entry to confirmed."""
    unmatched = list(_entries(old))
    receipts = 0
    for entry in _entries(new):
        if entry in unmatched:
            unmatched.remove(entry)  # unchanged, so not part of this change
        elif _records_receipt(entry):
            receipts += 1
    if receipts:
        return (
            f"{receipts} {'entry' if receipts == 1 else 'entries'} would record money as "
            "received; recording receipts is done manually, an agent may only propose expected "
            "entries (confirmed: false) or reversals (negative amounts)"
        )
    return None


def _closed_tasks_append_only(old: str, new: str) -> str | None:
    """A task that is already done is history: nothing about it may change except that more text
    is added to the end of its notes. Closing an open task, and adding new tasks, are free."""
    after = {e.get("id"): e for e in _entries(new) if isinstance(e, dict) and "id" in e}
    changed = 0
    for entry in _entries(old):
        if not (isinstance(entry, dict) and entry.get("status") == "done" and "id" in entry):
            continue
        current = after.get(entry["id"])
        if current is None:
            changed += 1
            continue
        before_notes = str(entry.get("notes") or "")
        after_notes = str(current.get("notes") or "")
        others_same = {k: v for k, v in entry.items() if k != "notes"} == {
            k: v for k, v in current.items() if k != "notes"
        }
        if not others_same or not after_notes.startswith(before_notes.rstrip()):
            changed += 1
    if changed:
        return (
            f"{changed} closed task(s) would be changed; a closed task is history, so correct it "
            "by appending a note instead"
        )
    return None


def _append_only(old: str, new: str) -> str | None:
    if new.startswith(old):
        return None
    return "existing content would be changed; this file is append-only, add entries at the end"


def _lead_closed(lead: dict[str, Any]) -> bool:
    return lead.get("stage") in ("won", "lost") or lead.get("closed") is not None


def _leads_manual_close(old: str, new: str) -> str | None:
    before = {e.get("id"): e for e in _entries(old) if isinstance(e, dict)}
    closing = 0
    for lead in _entries(new):
        if not isinstance(lead, dict) or not _lead_closed(lead):
            continue
        prior = before.get(lead.get("id"))
        if prior is None or not _lead_closed(prior):
            closing += 1
    if closing:
        return (
            f"{closing} lead(s) would be closed; closing a lead is done manually, not by an agent"
        )
    return None


RULES: dict[str, Callable[[str, str], str | None]] = {
    "confirmed-payments-settled": _confirmed_payments_settled,
    "no-agent-receipts": _no_agent_receipts,
    "closed-tasks-append-only": _closed_tasks_append_only,
    "append-only": _append_only,
    "leads-manual-close": _leads_manual_close,
}


# Rules that restrain agents, not the user. A change the user files through their own commands
# (for example confirming a payment) is checked against every rule except these.
AGENT_ONLY_RULES = frozenset({"no-agent-receipts"})


def check_rules(policy: Policy, file: str, old: str, new: str) -> list[Violation]:
    """Run every rule the policy configures for ``file``; empty means the change is acceptable."""
    violations = []
    for name, config in policy.rules.items():
        if file not in config.files:
            continue
        try:
            reason = RULES[name](old, new)
        except _Unreadable as exc:
            reason = str(exc)
        if reason:
            violations.append(Violation(rule=name, file=file, reason=reason))
    return violations
