"""Who a record belongs to: a client, or the business itself.

Every business has internal work (its own website, tooling, admin). The engine models that as
``SelfOwner`` so no deployment needs a magic string. The deployment config names the self entity
(its slug); the adapter translates that slug to ``SelfOwner`` at the edge.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class ClientOwner(BaseModel):
    model_config = ConfigDict(frozen=True)
    kind: Literal["client"] = "client"
    slug: str


class SelfOwner(BaseModel):
    model_config = ConfigDict(frozen=True)
    kind: Literal["self"] = "self"


Owner = Annotated[ClientOwner | SelfOwner, Field(discriminator="kind")]


def owner_from_ref(ref: str, self_slug: str) -> ClientOwner | SelfOwner:
    """Translate a raw ``client_ref`` / ``owner`` value into an Owner."""
    return SelfOwner() if ref == self_slug else ClientOwner(slug=ref)


def owner_label(owner: ClientOwner | SelfOwner, self_slug: str) -> str:
    """Inverse of owner_from_ref, for display and tool output."""
    return self_slug if isinstance(owner, SelfOwner) else owner.slug
