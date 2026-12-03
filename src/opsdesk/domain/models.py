"""Entity models. Facts only: derived figures (balance, totals) live in calc.py, never here.

Type-level invariants:
- Engagement, Payment and Lead carry a ``client`` (ClientOwner): the business itself has no deals,
  payments or pipeline.
- Task, HoursLog and Reminder carry an ``owner`` (ClientOwner | SelfOwner).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, model_validator

from .dates import PartialDateField, month_key
from .money import Money
from .ownership import ClientOwner, Owner, SelfOwner


def _to_decimal(v: Any) -> Any:
    return Decimal(str(v)) if isinstance(v, float) else v


Num = Annotated[Decimal, BeforeValidator(_to_decimal)]


class Record(BaseModel):
    # extra="ignore": real-world files carry fields the engine doesn't model (yet).
    model_config = ConfigDict(frozen=True, extra="ignore")


class LogEntry(Record):
    date: PartialDateField  # real logs mix YYYY-MM and YYYY-MM-DD
    event: str
    note: str | None = None


class Client(Record):
    slug: str
    name: str
    contact: str | None = None
    service_category: str | None = None
    project_ref: str | None = None
    body: str = ""


class SelfProfile(Record):
    slug: str
    name: str
    project_ref: str | None = None
    log: list[LogEntry] = []
    body: str = ""


class Engagement(Record):
    id: str
    client: ClientOwner
    offer_ref: str | None = None
    service_ref: str | None = None
    cadence: Literal["hourly", "retainer", "one-time", "yearly"]
    hourly_rate: Money | None = None
    included_hours: Num | None = None
    current_price: Money | None = None  # base price BEFORE any term discount
    term_length: str | None = None
    term_discount_pct: Num | None = None
    includes: list[str] = []
    status: Literal["active", "paused", "delivered", "completed", "churned"]
    started: PartialDateField | None = None  # often month-level (YYYY-MM) in real data
    log: list[LogEntry] = []

    @model_validator(mode="after")
    def _offer_xor_service(self) -> Engagement:
        if self.offer_ref not in (None, "bespoke") and self.service_ref:
            raise ValueError("set offer_ref or service_ref, not both")
        return self


class Payment(Record):
    client: ClientOwner
    engagement_id: str | None = None
    date: PartialDateField
    amount: Money
    confirmed: bool
    note: str | None = None


class Task(Record):
    id: str
    owner: Owner
    title: str
    notes: str | None = None
    status: Literal["open", "in-progress", "blocked", "done"]
    blocked_by: str | None = None
    created: date | None = None
    done: date | None = None

    @property
    def is_urgent(self) -> bool:
        return self.title.startswith("URGENT:")


class HoursLog(Record):
    owner: Owner
    task_ref: str | None = None
    date: date
    hours: Num
    billing_month: str | None = None  # YYYY-MM, only when billed in a different month than `date`
    billable: bool = True  # false = real time that is not charged
    covered_by_retainer: bool = False  # true = counts against a retainer's included hours
    note: str | None = None

    @model_validator(mode="after")
    def _covered_is_a_billable_client_hour(self) -> HoursLog:
        # Either combination could only be counted by guessing, so the entry is refused.
        if self.covered_by_retainer and not self.billable:
            raise ValueError("`covered_by_retainer` requires `billable` to be true")
        if self.covered_by_retainer and isinstance(self.owner, SelfOwner):
            raise ValueError("`covered_by_retainer` cannot be set on the business's own hours")
        return self

    @property
    def billed_month(self) -> str:
        return self.billing_month or month_key(self.date)


class Reminder(Record):
    subject: str
    owner: Owner
    due: PartialDateField | None = None  # None = undated: a watch item with no deadline
    time: str | None = None  # HH:MM, only meaningful with an exact-date `due`
    note: str | None = None
    done: bool = False

    @model_validator(mode="after")
    def _time_needs_exact_due(self) -> Reminder:
        if self.time and (self.due is None or not self.due.is_exact):
            raise ValueError("`time` requires an exact-date `due`")
        return self


class Lead(Record):
    id: str
    client: ClientOwner
    summary: str
    source: Literal["referral", "inbound", "returning-client", "outreach", "other"]
    stage: Literal["discovery", "offer-sent", "negotiating", "won", "lost", "dormant"]
    offer_ref: str | None = None
    service_ref: str | None = None
    hourly_rate: Money | None = None
    quoted: Money | None = None
    opened: date | None = None
    closed: date | None = None
    engagement_id: str | None = None
    lost_reason: str | None = None
    log: list[LogEntry] = []
