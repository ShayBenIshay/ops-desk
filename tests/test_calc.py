from decimal import Decimal

import pytest

from opsdesk.domain.calc import (
    BalanceNotDefined,
    compute_balance,
    hours_summary,
    net_monthly,
    term_months,
)
from opsdesk.domain.money import CurrencyMismatch, Money
from opsdesk.domain.ownership import ClientOwner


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
    assert october.billed_hours == Decimal("5.5")  # 2.5 + 3
    assert october.carried_out_hours == Decimal("1.5")  # dated 10-29, billed in November
    november = hours_summary(oak, "2026-11")
    assert november.billed_hours == Decimal("3.5")  # 1.5 carried in + 2
    assert november.carried_in_hours == Decimal("1.5")
