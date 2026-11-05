"""Money as Decimal + currency. Never a float; never summed across currencies."""

from __future__ import annotations

from collections.abc import Iterable
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

_SYMBOLS = {"₪": "ILS", "$": "USD", "€": "EUR"}
_CENT = Decimal("0.01")


class CurrencyMismatch(ValueError):
    """Raised instead of silently mixing currencies."""


class Money(BaseModel):
    model_config = ConfigDict(frozen=True)

    amount: Decimal
    currency: str

    @field_validator("amount", mode="before")
    @classmethod
    def _amount(cls, v: Any) -> Any:
        # float -> str -> Decimal avoids binary-float artifacts like 0.1 + 0.2.
        return Decimal(str(v)) if isinstance(v, float) else v

    @field_validator("currency")
    @classmethod
    def _currency(cls, v: str) -> str:
        v = _SYMBOLS.get(v.strip(), v.strip().upper())
        if not v:
            raise ValueError("currency is required")
        return v

    @classmethod
    def zero(cls, currency: str) -> Money:
        return cls(amount=Decimal(0), currency=currency)

    def _check(self, other: Money) -> None:
        if self.currency != other.currency:
            raise CurrencyMismatch(f"cannot combine {self.currency} with {other.currency}")

    def __add__(self, other: Money) -> Money:
        self._check(other)
        return Money(amount=self.amount + other.amount, currency=self.currency)

    def __sub__(self, other: Money) -> Money:
        self._check(other)
        return Money(amount=self.amount - other.amount, currency=self.currency)

    def scaled(self, factor: Decimal | int) -> Money:
        """Multiply and round to cents (half-up)."""
        amount = (self.amount * Decimal(factor)).quantize(_CENT, rounding=ROUND_HALF_UP)
        return Money(amount=amount, currency=self.currency)

    def __str__(self) -> str:
        return f"{self.amount:,.2f} {self.currency}"


def total(items: Iterable[Money], currency: str) -> Money:
    """Sum money in one currency; an item in another currency raises CurrencyMismatch."""
    result = Money.zero(currency)
    for item in items:
        result = result + item
    return result
