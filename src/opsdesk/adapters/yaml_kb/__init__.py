"""Adapter for the file layout used by Business KB-style knowledge bases.

    clients/<slug>.md          Markdown + YAML frontmatter
    <self profile>.md          the business itself (filename comes from config)
    engagements.yaml  payments.yaml  tasks.yaml  hours.yaml  reminders.yaml  leads.yaml
                               each a bare top-level list; missing files are treated as empty

Files are re-read on every call, so edits made while a session is running are always visible.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

import yaml
from pydantic import BaseModel, ValidationError

from opsdesk.adapters.base import DataError
from opsdesk.config import Config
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
from opsdesk.domain.ownership import ClientOwner, Owner, SelfOwner, owner_from_ref

T = TypeVar("T")
_FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", re.DOTALL)

# Each list file, its model and the raw key the loader turns into `owner` / `client`. Keyed by the
# names in config.DOCTOR_SOURCES; the loaders below read the same files with the same models.
_LIST_FILES: dict[str, tuple[str, type[BaseModel], str]] = {
    "engagements": ("engagements.yaml", Engagement, "client_ref"),
    "payments": ("payments.yaml", Payment, "client_ref"),
    "tasks": ("tasks.yaml", Task, "client_ref"),
    "hours": ("hours.yaml", HoursLog, "client_ref"),
    "reminders": ("reminders.yaml", Reminder, "owner"),
    "leads": ("leads.yaml", Lead, "client_ref"),
}
_FILLED_BY_LOADER = {"slug", "body"}  # Markdown records: from the file name and the body


@dataclass(frozen=True)
class FieldReport:
    """Top-level keys one source's records carry that the engine does not model. Key names only,
    never a value: the caller decides which names are safe to print."""

    source: str  # e.g. "hours.yaml" or "clients/*.md"
    unit: str  # "entries" or "files"
    records: int
    modeled: frozenset[str]
    unmodeled: dict[str, int]  # key -> how many records carry it


class YamlKb:
    def __init__(self, root: Path, self_slug: str, self_profile_file: str):
        self.root = Path(root)
        self.self_slug = self_slug
        self._self_profile_file = self_profile_file

    @classmethod
    def from_config(cls, config: Config) -> YamlKb:
        return cls(config.data_dir, config.self_entity.slug, config.self_entity.profile)

    # --- owners -----------------------------------------------------------------------------

    def resolve_owner(self, ref: str) -> ClientOwner | SelfOwner:
        return owner_from_ref(ref, self.self_slug)

    def _client_only(self, row: dict[str, Any]) -> dict[str, Any]:
        ref = row.pop("client_ref")
        if ref == self.self_slug:
            raise DataError(f"'{ref}' is the self entity, which cannot have this kind of record")
        row["client"] = ClientOwner(slug=ref)
        return row

    def _either(self, key: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
        def convert(row: dict[str, Any]) -> dict[str, Any]:
            row["owner"] = self.resolve_owner(row.pop(key))
            return row

        return convert

    # --- file loading -----------------------------------------------------------------------

    def _rows(
        self, filename: str, model: type[T], prepare: Callable[[dict[str, Any]], dict[str, Any]]
    ) -> list[T]:
        path = self.root / filename
        if not path.exists():
            return []
        return self._parse_rows(filename, path.read_text(encoding="utf-8"), model, prepare)

    def validate_text(self, filename: str, text: str) -> None:
        """Run the loader's own parsing over proposed file content; raises DataError if it would
        not load. The message names the file, entry and fields, never values."""
        if filename == "tasks.yaml":
            self._parse_rows(filename, text, Task, self._either("client_ref"))
        elif filename == "payments.yaml":
            self._parse_rows(filename, text, Payment, self._client_only)
        else:
            raise DataError(f"{filename}: no loader to validate this file")

    def _parse_rows(
        self,
        filename: str,
        text: str,
        model: type[T],
        prepare: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> list[T]:
        raw = yaml.safe_load(text) or []
        if not isinstance(raw, list):
            raise DataError(f"{filename}: expected a top-level list")
        out: list[T] = []
        for i, row in enumerate(raw, 1):
            try:
                out.append(model(**prepare(dict(row))))
            except ValidationError as exc:
                raise DataError(f"{filename} entry {i}: {_describe(exc)}") from exc
            except (DataError, KeyError, TypeError) as exc:
                raise DataError(f"{filename} entry {i}: {exc}") from exc
        return out

    def _markdown(self, path: Path) -> tuple[dict[str, Any], str]:
        match = _FRONTMATTER.match(path.read_text(encoding="utf-8"))
        if not match:
            raise DataError(f"{path.name}: missing YAML frontmatter")
        return yaml.safe_load(match[1]) or {}, match[2].strip()

    # --- queries ----------------------------------------------------------------------------

    def clients(self) -> list[Client]:
        folder = self.root / "clients"
        if not folder.exists():
            return []
        return [self._client_from(p) for p in sorted(folder.glob("*.md"))]

    def client(self, slug: str) -> Client | None:
        path = self.root / "clients" / f"{slug}.md"
        return self._client_from(path) if path.exists() else None

    def _client_from(self, path: Path) -> Client:
        meta, body = self._markdown(path)
        try:
            return Client(slug=path.stem, body=body, **meta)
        except ValidationError as exc:
            raise DataError(f"clients/{path.name}: {_describe(exc)}") from exc

    def self_profile(self) -> SelfProfile:
        path = self.root / self._self_profile_file
        meta, body = self._markdown(path)
        try:
            return SelfProfile(slug=self.self_slug, body=body, **meta)
        except ValidationError as exc:
            raise DataError(f"{path.name}: {_describe(exc)}") from exc

    def engagements(self, client: ClientOwner | None = None) -> list[Engagement]:
        rows = self._rows("engagements.yaml", Engagement, self._client_only)
        return [e for e in rows if client is None or e.client == client]

    def payments(
        self,
        client: ClientOwner | None = None,
        engagement_id: str | None = None,
        confirmed: bool | None = None,
    ) -> list[Payment]:
        rows = self._rows("payments.yaml", Payment, self._client_only)
        return [
            p
            for p in rows
            if (client is None or p.client == client)
            and (engagement_id is None or p.engagement_id == engagement_id)
            and (confirmed is None or p.confirmed == confirmed)
        ]

    def tasks(self, owner: Owner | None = None, status: str | None = None) -> list[Task]:
        rows = self._rows("tasks.yaml", Task, self._either("client_ref"))
        return [t for t in rows if (owner is None or t.owner == owner) and _match(t.status, status)]

    def hours(self, owner: Owner | None = None) -> list[HoursLog]:
        rows = self._rows("hours.yaml", HoursLog, self._either("client_ref"))
        return [h for h in rows if owner is None or h.owner == owner]

    def reminders(self, owner: Owner | None = None, include_done: bool = False) -> list[Reminder]:
        rows = self._rows("reminders.yaml", Reminder, self._either("owner"))
        return [
            r for r in rows if (owner is None or r.owner == owner) and (include_done or not r.done)
        ]

    def leads(self, stage: str | None = None) -> list[Lead]:
        rows = self._rows("leads.yaml", Lead, self._client_only)
        return [lead for lead in rows if _match(lead.stage, stage)]

    # --- schema drift -----------------------------------------------------------------------

    def unmodeled_fields(self) -> dict[str, FieldReport]:
        """Per source, the top-level keys its records carry that the engine does not model.

        Keys come from the parsed YAML only, never from scanning text, so words inside a note
        cannot turn up here. A missing or unreadable source is left out: the loaders report it.
        """
        out: dict[str, FieldReport] = {}
        folder = self.root / "clients"
        clients = sorted(folder.glob("*.md")) if folder.exists() else []
        metas = [m for m in (_frontmatter_keys(p) for p in clients) if m is not None]
        if metas:
            out["clients"] = _report("clients/*.md", "files", metas, _markdown_fields(Client))
        profile = _frontmatter_keys(self.root / self._self_profile_file)
        if profile is not None:
            out["self_profile"] = _report(
                self._self_profile_file, "files", [profile], _markdown_fields(SelfProfile)
            )
        for name, (filename, model, ref) in _LIST_FILES.items():
            rows = _list_keys(self.root / filename)
            if rows is not None:
                modeled = (set(model.model_fields) - {"owner", "client"}) | {ref}
                out[name] = _report(filename, "entries", rows, modeled)
        return out


def _markdown_fields(model: type[BaseModel]) -> set[str]:
    return set(model.model_fields) - _FILLED_BY_LOADER


def _report(source: str, unit: str, rows: list[set[str]], modeled: set[str]) -> FieldReport:
    counts = Counter(key for keys in rows for key in keys - modeled)
    return FieldReport(source, unit, len(rows), frozenset(modeled), dict(counts))


def _list_keys(path: Path) -> list[set[str]] | None:
    """The key set of each mapping entry in a list file; None if missing or unreadable."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return None
    if not isinstance(data, list):
        return None
    return [{str(k) for k in row} for row in data if isinstance(row, dict)]


def _frontmatter_keys(path: Path) -> set[str] | None:
    try:
        match = _FRONTMATTER.match(path.read_text(encoding="utf-8"))
        meta = yaml.safe_load(match[1]) if match else None
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return None
    return {str(k) for k in meta} if isinstance(meta, dict) else None


def _describe(exc: ValidationError) -> str:
    """Field paths and reasons only. Pydantic's own text embeds the offending value, and these
    messages reach logs and the model, so real data must not ride along in them."""
    return "; ".join(
        f"{'.'.join(str(p) for p in e['loc']) or 'record'}: {e['msg']}" for e in exc.errors()
    )


def _match(value: str, wanted: str | None) -> bool:
    return wanted is None or value == wanted
