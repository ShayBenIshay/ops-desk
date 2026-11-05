"""The seam between the engine and a deployment's data."""

from __future__ import annotations

from typing import Protocol

from opsdesk.domain.models import (
    Client,
    Engagement,
    HoursLog,
    Lead,
    Payment,
    Reminder,
    SelfProfile,
    Task,
)
from opsdesk.domain.ownership import ClientOwner, Owner, SelfOwner


class DataError(ValueError):
    """A data file is malformed or breaks a model invariant. Message names the file and entry."""


class DataSource(Protocol):
    """Read-only in phase 1. Everything above this line sees Owner, never raw `client_ref`."""

    self_slug: str

    def resolve_owner(self, ref: str) -> ClientOwner | SelfOwner: ...
    def clients(self) -> list[Client]: ...
    def client(self, slug: str) -> Client | None: ...
    def self_profile(self) -> SelfProfile: ...
    def engagements(self, client: ClientOwner | None = None) -> list[Engagement]: ...
    def payments(
        self,
        client: ClientOwner | None = None,
        engagement_id: str | None = None,
        confirmed: bool | None = None,
    ) -> list[Payment]: ...
    def tasks(self, owner: Owner | None = None, status: str | None = None) -> list[Task]: ...
    def hours(self, owner: Owner | None = None) -> list[HoursLog]: ...
    def reminders(
        self, owner: Owner | None = None, include_done: bool = False
    ) -> list[Reminder]: ...
    def leads(self, stage: str | None = None) -> list[Lead]: ...
