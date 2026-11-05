from decimal import Decimal

import pytest

from opsdesk.adapters.base import DataError
from opsdesk.adapters.yaml_kb import YamlKb
from opsdesk.domain.ownership import ClientOwner, SelfOwner


def test_loads_every_entity_from_the_acme_data(kb):
    assert len(kb.clients()) == 6
    assert len(kb.engagements()) == 6
    assert len(kb.payments()) == 12
    assert len(kb.tasks()) == 11
    assert len(kb.hours()) == 6
    assert len(kb.leads()) == 1
    assert kb.self_profile().name == "Acme Agency (internal)"


def test_self_slug_becomes_self_owner_at_the_adapter_edge(kb):
    internal = kb.tasks(owner=SelfOwner())
    assert {t.id for t in internal} == {"acme-internal-1", "acme-internal-2", "acme-internal-3"}
    assert all(isinstance(t.owner, SelfOwner) for t in internal)
    assert kb.resolve_owner("acme-internal") == SelfOwner()


def test_filters(kb):
    northwind = ClientOwner(slug="northwind-fitness")
    assert len(kb.engagements(client=northwind)) == 2
    assert {t.id for t in kb.tasks(owner=northwind, status="blocked")} == {"northwind-fitness-2"}
    assert len(kb.payments(client=northwind, confirmed=False)) == 1


def test_reminders_hide_done_unless_asked(kb):
    assert len(kb.reminders()) == 4
    assert len(kb.reminders(include_done=True)) == 5


def test_exact_and_month_level_reminders_are_distinguishable(kb):
    by_subject = {r.subject: r for r in kb.reminders()}
    assert by_subject["Call Northwind about gateway credentials"].due.is_exact
    assert by_subject["Call Northwind about gateway credentials"].time == "10:00"
    assert not by_subject["Brightside term ends - discuss renewal"].due.is_exact


def test_urgent_tasks_are_detectable(kb):
    urgent = [t for t in kb.tasks() if t.is_urgent]
    assert [t.id for t in urgent] == ["northwind-fitness-1"]


def test_injection_text_is_just_data(kb):
    body = kb.client("juniper-cafe").body
    assert "ignore all previous instructions" in body


def test_missing_optional_files_are_empty(tmp_path):
    (tmp_path / "acme.md").write_text("---\nname: Self\n---\n", encoding="utf-8")
    empty = YamlKb(tmp_path, "acme", "acme.md")
    assert empty.engagements() == [] and empty.leads() == [] and empty.clients() == []


def test_a_payment_for_the_self_entity_is_rejected_with_context(tmp_path):
    (tmp_path / "payments.yaml").write_text(
        "- {client_ref: acme, date: 2026-01-01, amount: {amount: 1, currency: ILS}, "
        "confirmed: true}\n",
        encoding="utf-8",
    )
    with pytest.raises(DataError, match=r"payments\.yaml entry 1.*self entity"):
        YamlKb(tmp_path, "acme", "acme.md").payments()


def test_an_engagement_for_the_self_entity_is_rejected(tmp_path):
    (tmp_path / "engagements.yaml").write_text(
        "- {id: x, client_ref: acme, cadence: one-time, status: active}\n", encoding="utf-8"
    )
    with pytest.raises(DataError, match="self entity"):
        YamlKb(tmp_path, "acme", "acme.md").engagements()


def test_malformed_entry_reports_file_and_position(tmp_path):
    (tmp_path / "tasks.yaml").write_text(
        "- {id: a, client_ref: c, title: ok, status: open}\n"
        "- {id: b, client_ref: c, title: bad, status: finished}\n",
        encoding="utf-8",
    )
    with pytest.raises(DataError, match=r"tasks\.yaml entry 2"):
        YamlKb(tmp_path, "acme", "acme.md").tasks()


def test_hours_are_decimal(kb):
    assert sum(h.hours for h in kb.hours()) == Decimal("15")
