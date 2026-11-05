from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from opsdesk.domain.dates import PartialDate
from opsdesk.domain.models import Reminder
from opsdesk.domain.money import CurrencyMismatch, Money, total
from opsdesk.domain.ownership import ClientOwner, SelfOwner, owner_from_ref


def ils(x) -> Money:
    return Money(amount=Decimal(str(x)), currency="ILS")


def test_float_input_does_not_leak_binary_artifacts():
    assert Money(amount=0.1, currency="ILS").amount + Money(amount=0.2, currency="ILS").amount == (
        Decimal("0.3")
    )


def test_currency_symbols_are_normalised():
    assert Money(amount=5, currency="₪").currency == "ILS"
    assert Money(amount=5, currency="usd").currency == "USD"


def test_adding_different_currencies_raises():
    with pytest.raises(CurrencyMismatch):
        ils(1) + Money(amount=1, currency="USD")


def test_total_of_empty_is_zero_in_requested_currency():
    assert total([], "ILS") == Money.zero("ILS")


def test_total_rejects_a_stray_currency():
    with pytest.raises(CurrencyMismatch):
        total([ils(1), Money(amount=1, currency="USD")], "ILS")


def test_scaled_rounds_half_up_to_cents():
    assert ils("2000").scaled(Decimal("0.95")).amount == Decimal("1900.00")
    assert ils("0.05").scaled(Decimal("0.5")).amount == Decimal("0.03")  # 0.025 -> half up


def test_partial_date_month_and_exact():
    assert PartialDate.parse("2026-11").is_exact is False
    exact = PartialDate.parse("2026-11-12")
    assert exact.is_exact and exact.to_date() == date(2026, 11, 12)
    assert PartialDate.parse(date(2026, 11, 12)) == exact
    assert str(PartialDate.parse("2026-11")) == "2026-11"


@pytest.mark.parametrize("bad", ["2026-13", "2026-02-30", "11/2026", "", 5])
def test_partial_date_rejects_garbage(bad):
    with pytest.raises(ValueError):
        PartialDate.parse(bad)


def test_month_level_month_to_date_raises():
    with pytest.raises(ValueError):
        PartialDate.parse("2026-11").to_date()


def test_reminder_time_requires_exact_due():
    base = {"subject": "x", "owner": SelfOwner(), "time": "10:00"}
    Reminder(**base, due="2026-11-12")
    with pytest.raises(ValidationError):
        Reminder(**base, due="2026-11")
    with pytest.raises(ValidationError):
        Reminder(**base, due=None)  # an undated reminder cannot have a time either


def test_owner_from_ref_maps_the_configured_slug_to_self():
    assert owner_from_ref("acme-internal", "acme-internal") == SelfOwner()
    assert owner_from_ref("brightside-bakery", "acme-internal") == ClientOwner(
        slug="brightside-bakery"
    )
