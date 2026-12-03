"""Derived figures, computed on request and never stored ("compute, don't store").

The model gets these through tools so it never does arithmetic itself.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from decimal import Decimal

from pydantic import BaseModel

from .models import Engagement, HoursLog, Payment
from .money import Money, total


class BalanceNotDefined(ValueError):
    """The engagement has no fixed billable total (open-ended retainer, hourly, or no price)."""


def term_months(term: str | None) -> int | None:
    if not term:
        return None
    match = re.fullmatch(r"\s*(\d+)\s*(mo|m|y)\s*", term.lower())
    if not match:
        raise ValueError(f"unrecognised term_length {term!r} (expected e.g. '6mo' or '1y')")
    n = int(match[1])
    return n * 12 if match[2] == "y" else n


def net_monthly(e: Engagement) -> Money:
    """Monthly amount actually billed: current_price less the term discount."""
    if e.current_price is None:
        raise BalanceNotDefined(f"{e.id} has no current_price")
    if e.term_discount_pct:
        return e.current_price.scaled(1 - e.term_discount_pct / Decimal(100))
    return e.current_price


def billed_total(e: Engagement) -> Money:
    """Total contract value, where one exists."""
    if e.current_price is None:
        raise BalanceNotDefined(f"{e.id} has no current_price")
    if e.cadence in ("one-time", "yearly"):
        return e.current_price
    months = term_months(e.term_length)
    if e.cadence == "retainer" and months:
        return net_monthly(e).scaled(months)
    raise BalanceNotDefined(
        f"{e.id} is {e.cadence} with no fixed term, so it has no total to compare payments against"
    )


class Balance(BaseModel):
    engagement_id: str
    billed: Money
    paid: Money
    outstanding: Money
    confirmed_payment_count: int
    expected_unconfirmed: Money
    # Same-client payments with no engagement_id: not counted above, but the caller should know.
    unlinked_payment_count: int
    # Exactly the payments that make up `paid`, so the figure can always be checked.
    counted_payments: list[Payment] = []

    @property
    def overpaid(self) -> bool:
        """Paid more than the engagement's fixed total. Usually means payments recorded against
        this engagement include work that the total does not cover (e.g. hourly work billed
        on top of a retainer), not that the client really overpaid."""
        return self.outstanding.amount < 0


def compute_balance(e: Engagement, client_payments: Iterable[Payment]) -> Balance:
    """Billed minus confirmed payments for this engagement.

    Raises BalanceNotDefined if there is no fixed total, CurrencyMismatch if any counted payment
    is in a different currency than the engagement's price.
    """
    billed = billed_total(e)
    currency = billed.currency
    payments = list(client_payments)
    own = [p for p in payments if p.engagement_id == e.id]
    unlinked = [p for p in payments if p.engagement_id is None]
    confirmed = [p for p in own if p.confirmed]
    expected = [p.amount for p in own if not p.confirmed]
    paid = total((p.amount for p in confirmed), currency)
    return Balance(
        engagement_id=e.id,
        billed=billed,
        paid=paid,
        outstanding=billed - paid,
        confirmed_payment_count=len(confirmed),
        expected_unconfirmed=total(expected, currency),
        unlinked_payment_count=len(unlinked),
        counted_payments=confirmed,
    )


class HoursSummary(BaseModel):
    month: str
    to_bill_hours: Decimal  # billable, not covered: billed at the hourly rate
    covered_hours: Decimal  # billable, counted against a retainer's included hours
    unbilled_hours: Decimal  # billable: false, worked but not charged
    billable_hours: Decimal  # to_bill + covered
    total_hours: Decimal  # every entry: the hours worked
    entry_count: int
    carried_out_hours: Decimal  # dated in `month` but billed in another month
    carried_in_hours: Decimal  # dated in another month but billed in `month`


def hours_summary(logs: Iterable[HoursLog], month: str) -> HoursSummary:
    """Hours in ``month``, split by how they are charged.

    Every entry counts in the month it bills in (``billing_month``, else the month of its date) and
    in exactly one of to_bill / covered / unbilled.
    """
    to_bill = covered = unbilled = out = inn = Decimal(0)
    count = 0
    for log in logs:
        dated_here = f"{log.date.year:04d}-{log.date.month:02d}" == month
        billed_here = log.billed_month == month
        if billed_here:
            if not log.billable:
                unbilled += log.hours
            elif log.covered_by_retainer:
                covered += log.hours
            else:
                to_bill += log.hours
            count += 1
            if not dated_here:
                inn += log.hours
        elif dated_here:
            out += log.hours
    return HoursSummary(
        month=month,
        to_bill_hours=to_bill,
        covered_hours=covered,
        unbilled_hours=unbilled,
        billable_hours=to_bill + covered,
        total_hours=to_bill + covered + unbilled,
        entry_count=count,
        carried_out_hours=out,
        carried_in_hours=inn,
    )


class AmbiguousRetainer(ValueError):
    """More than one retainer could hold the allowance; hours do not say which one they count
    against, so none is chosen."""

    def __init__(self, ids: list[str]):
        super().__init__(
            f"more than one active retainer with included hours ({', '.join(ids)}); hours do not "
            "say which one they count against"
        )


class RetainerAllowance(BaseModel):
    engagement_id: str
    included_hours: Decimal
    covered_hours: Decimal  # the month's billable hours counted against the allowance
    hours_left: Decimal  # included - covered, never below 0
    over_allowance_hours: Decimal  # covered beyond the included hours, never below 0


def retainer_with_allowance(engagements: Iterable[Engagement]) -> Engagement | None:
    """The owner's one active or paused retainer with ``included_hours``; None if there is none.

    Uses today's status and allowance: a retainer since completed or churned does not count, even
    for a month when it was active. Raises AmbiguousRetainer rather than guess between several.
    """
    candidates = [
        e
        for e in engagements
        if e.cadence == "retainer"
        and e.included_hours is not None
        and e.status in ("active", "paused")
    ]
    if len(candidates) > 1:
        raise AmbiguousRetainer([e.id for e in candidates])
    return candidates[0] if candidates else None


def retainer_allowance(e: Engagement, month: HoursSummary) -> RetainerAllowance:
    """How much of the retainer's included hours ``month`` used and has left."""
    if e.included_hours is None:
        raise ValueError(f"{e.id} has no included_hours")
    included, covered = e.included_hours, month.covered_hours
    return RetainerAllowance(
        engagement_id=e.id,
        included_hours=included,
        covered_hours=covered,
        hours_left=max(included - covered, Decimal(0)),
        over_allowance_hours=max(covered - included, Decimal(0)),
    )
