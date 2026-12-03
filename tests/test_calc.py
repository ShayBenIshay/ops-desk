from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from opsdesk.domain.calc import (
    BalanceNotDefined,
    compute_balance,
    hours_summary,
    net_monthly,
    term_months,
)
from opsdesk.domain.models import HoursLog
from opsdesk.domain.money import CurrencyMismatch, Money
from opsdesk.domain.ownership import ClientOwner, SelfOwner


def balance_for(kb, engagement_id):
    engagement = next(e for e in kb.engagements() if e.id == engagement_id)
    return compute_balance(engagement, kb.payments(client=engagement.client))


def ils(x) -> Money:
    return Money(amount=Decimal(str(x)), currency="ILS")


def test_term_months_parsing():
    assert term_months("6mo") == 6
    assert term_months("1y") == 12
    assert term_months(None) is None
    with pytest.raises(ValueError):
        term_months("soon")


def test_discount_is_applied_in_code(kb):
    brightside = next(e for e in kb.engagements() if e.id == "brightside-bakery")
    assert net_monthly(brightside) == ils("1900.00")


def test_fixed_term_retainer_balance(kb):
    b = balance_for(kb, "brightside-bakery")
    assert b.billed == ils("11400.00")  # 1,900 x 6
    assert b.paid == ils("7600.00")  # 4 confirmed; the unconfirmed 5th does not count
    assert b.outstanding == ils("3800.00")
    assert b.confirmed_payment_count == 4
    assert b.expected_unconfirmed == ils("1900.00")


def test_one_time_balance_with_two_engagements_picks_the_right_payments(kb):
    b = balance_for(kb, "northwind-fitness-project-2026")
    assert (b.billed, b.paid, b.outstanding) == (ils(12000), ils(6000), ils(6000))
    assert b.expected_unconfirmed == ils(6000)  # installment 2, not yet received


def test_unlinked_payments_are_flagged_not_assigned(kb):
    b = balance_for(kb, "northwind-fitness-project-2026")
    assert b.unlinked_payment_count == 1  # the 500 ILS deposit
    assert b.paid == ils(6000)  # ...and it is NOT silently counted


def test_overpaid_is_detected(kb):
    b = balance_for(kb, "lakeside-yoga")
    assert b.billed == ils("10800.00") and b.paid == ils("13050.00")
    assert b.outstanding == ils("-2250.00") and b.overpaid
    assert len(b.counted_payments) == 2


def test_exactly_paid_and_underpaid_are_not_overpaid(kb):
    assert not balance_for(kb, "pinecrest-clinic").overpaid
    assert not balance_for(kb, "brightside-bakery").overpaid


def test_fully_paid_is_exactly_zero(kb):
    assert balance_for(kb, "pinecrest-clinic").outstanding == ils("0.00")


def test_open_ended_retainer_has_no_balance(kb):
    with pytest.raises(BalanceNotDefined):
        balance_for(kb, "northwind-fitness-retainer")


def test_hourly_engagement_has_no_balance(kb):
    with pytest.raises(BalanceNotDefined):
        balance_for(kb, "oak-and-ivy-studio")


def test_usd_payment_against_ils_price_refuses_to_guess(kb):
    with pytest.raises(CurrencyMismatch):
        balance_for(kb, "harbor-legal")


def test_hours_honor_billing_month_overrides(kb):
    oak = kb.hours(owner=ClientOwner(slug="oak-and-ivy-studio"))
    october = hours_summary(oak, "2026-10")
    assert october.to_bill_hours == Decimal("5.5")  # 2.5 + 3
    assert october.carried_out_hours == Decimal("1.5")  # dated 10-29, billed in November
    november = hours_summary(oak, "2026-11")
    assert november.to_bill_hours == Decimal("3.5")  # 1.5 carried in + 2
    assert november.carried_in_hours == Decimal("1.5")


# --- hours flags: billable and covered_by_retainer ------------------------------------------------


def entry(hours, day="2026-11-05", owner=None, **fields) -> HoursLog:
    return HoursLog(
        owner=owner or ClientOwner(slug="c"),
        date=date.fromisoformat(day),
        hours=Decimal(hours),
        **fields,
    )


def test_an_hour_is_billable_and_not_covered_unless_marked():
    e = entry("1")
    assert e.billable is True and e.covered_by_retainer is False


def test_each_hour_is_to_bill_covered_or_unbilled_and_the_totals_need_no_adding():
    logs = [
        entry("2"),
        entry("3", covered_by_retainer=True),
        entry("1.5", billable=False),
        entry("0.5"),
    ]
    s = hours_summary(logs, "2026-11")
    assert s.to_bill_hours == Decimal("2.5")  # billed at the hourly rate
    assert s.covered_hours == Decimal("3")  # paid by the retainer fee
    assert s.unbilled_hours == Decimal("1.5")  # worked, not charged
    assert s.billable_hours == Decimal("5.5")  # to bill + covered
    assert s.total_hours == Decimal("7")  # every entry
    assert s.entry_count == 4


def test_billing_month_moves_covered_and_unbilled_hours_too():
    logs = [
        entry("2", day="2026-10-30", billing_month="2026-11", covered_by_retainer=True),
        entry("1", day="2026-10-31", billing_month="2026-11", billable=False),
    ]
    october = hours_summary(logs, "2026-10")
    assert october.total_hours == 0 and october.carried_out_hours == Decimal("3")
    november = hours_summary(logs, "2026-11")
    assert (november.covered_hours, november.unbilled_hours) == (Decimal("2"), Decimal("1"))
    assert november.to_bill_hours == 0 and november.carried_in_hours == Decimal("3")


def test_a_covered_hour_must_be_billable():
    with pytest.raises(ValidationError, match="covered_by_retainer"):
        entry("1", billable=False, covered_by_retainer=True)


def test_the_business_own_hours_are_never_covered_by_a_retainer():
    with pytest.raises(ValidationError, match="covered_by_retainer"):
        entry("1", owner=SelfOwner(), covered_by_retainer=True)


def test_retainer_hours_on_the_acme_data(kb):
    brightside = kb.hours(owner=ClientOwner(slug="brightside-bakery"))
    s = hours_summary(brightside, "2026-11")
    assert s.to_bill_hours == Decimal("1.5")  # past the 5 included hours, billed on top
    assert s.covered_hours == Decimal("5")
    assert s.unbilled_hours == Decimal("0.5")
    assert (s.billable_hours, s.total_hours) == (Decimal("6.5"), Decimal("7"))


def test_unbilled_hours_on_the_acme_data(kb):
    oak = hours_summary(kb.hours(owner=ClientOwner(slug="oak-and-ivy-studio")), "2026-11")
    assert (oak.to_bill_hours, oak.unbilled_hours) == (Decimal("3.5"), Decimal("0.5"))
    assert oak.total_hours == Decimal("4")
    internal = hours_summary(kb.hours(owner=SelfOwner()), "2026-10")
    assert (internal.to_bill_hours, internal.unbilled_hours) == (0, Decimal("4"))
