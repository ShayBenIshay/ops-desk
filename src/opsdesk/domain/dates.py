"""Dates that may be month-level (YYYY-MM) or exact (YYYY-MM-DD)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Any

from pydantic import BeforeValidator

_PATTERN = re.compile(r"(\d{4})-(\d{2})(?:-(\d{2}))?")


@dataclass(frozen=True)
class PartialDate:
    year: int
    month: int
    day: int | None = None

    @classmethod
    def parse(cls, value: Any) -> PartialDate:
        if isinstance(value, PartialDate):
            return value
        if isinstance(value, datetime):
            value = value.date()
        if isinstance(value, date):
            return cls(value.year, value.month, value.day)
        if isinstance(value, str):
            match = _PATTERN.fullmatch(value.strip())
            if match:
                year, month = int(match[1]), int(match[2])
                day = int(match[3]) if match[3] else None
                date(year, month, day or 1)  # raises ValueError on e.g. month 13
                return cls(year, month, day)
        raise ValueError(f"expected YYYY-MM or YYYY-MM-DD, got {value!r}")

    @property
    def is_exact(self) -> bool:
        return self.day is not None

    @property
    def month_key(self) -> str:
        return f"{self.year:04d}-{self.month:02d}"

    def to_date(self) -> date:
        if self.day is None:
            raise ValueError(f"{self} is month-level, not an exact date")
        return date(self.year, self.month, self.day)

    def sort_key(self) -> tuple[int, int, int]:
        return (self.year, self.month, self.day or 0)

    def __str__(self) -> str:
        return f"{self.month_key}-{self.day:02d}" if self.day else self.month_key


PartialDateField = Annotated[PartialDate, BeforeValidator(PartialDate.parse)]


def month_key(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"
