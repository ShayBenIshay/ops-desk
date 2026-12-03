from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from opsdesk.domain.calc import (
    AmbiguousRetainer,
    BalanceNotDefined,
    compute_balance,
    hours_summary,
    net_monthly,
    retainer_allowance,
    retainer_with_allowance,
    term_months,
)
from opsdesk.domain.models import Engagement, HoursLog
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


# --- retainer hours left ------------------------------------------------------------------------


def deal(id="r", cadence="retainer", included="5", status="active") -> Engagement:
    return Engagement(
        id=id,
        client=ClientOwner(slug="c"),
        cadence=cadence,
        included_hours=Decimal(included) if included is not None else None,
        status=status,
    )


@pytest.mark.parametrize(
    ("covered", "left", "over"),
    [("3", "2", "0"), ("5", "0", "0"), ("6.5", "0", "1.5"), ("0", "5", "0")],
)
def test_hours_left_never_go_below_zero_and_the_excess_is_its_own_figure(covered, left, over):
    month = hours_summary([entry(covered, covered_by_retainer=True)], "2026-11")
    a = retainer_allowance(deal(), month)
    assert (a.engagement_id, a.included_hours, a.covered_hours) == ("r", 5, Decimal(covered))
    assert (a.hours_left, a.over_allowance_hours) == (Decimal(left), Decimal(over))


def test_only_hours_covered_by_the_retainer_use_the_allowance():
    logs = [entry("2", covered_by_retainer=True), entry("3"), entry("1", billable=False)]
    a = retainer_allowance(deal(), hours_summary(logs, "2026-11"))
    assert (a.covered_hours, a.hours_left) == (Decimal("2"), Decimal("3"))


def test_the_one_active_or_paused_retainer_with_included_hours_is_chosen():
    project = deal("p", cadence="one-time", included=None)
    assert retainer_with_allowance([project, deal("r")]).id == "r"
    assert retainer_with_allowance([deal("r", status="paused")]).id == "r"


@pytest.mark.parametrize(
    "deals",
    [
        [],
        [deal(cadence="hourly", included=None)],
        [deal(included=None)],  # a retainer with no allowance
        [deal(status="completed")],
        [deal(status="churned")],
        [deal(status="delivered")],
    ],
)
def test_no_allowance_when_no_retainer_qualifies(deals):
    assert retainer_with_allowance(deals) is None


def test_two_qualifying_retainers_are_never_guessed_between():
    with pytest.raises(AmbiguousRetainer) as caught:
        retainer_with_allowance([deal("c-a"), deal("c-b", status="paused")])
    assert "c-a" in str(caught.value) and "c-b" in str(caught.value)


def test_a_second_deal_does_not_hide_the_retainer_on_the_acme_data(kb):
    northwind = ClientOwner(slug="northwind-fitness")
    retainer = retainer_with_allowance(kb.engagements(client=northwind))
    assert retainer.id == "northwind-fitness-retainer"
    a = retainer_allowance(retainer, hours_summary(kb.hours(owner=northwind), "2026-11"))
    assert (a.included_hours, a.covered_hours, a.hours_left) == (4, Decimal("2.5"), Decimal("1.5"))
