from decimal import Decimal

import pytest

from opsdesk.adapters.base import DataError
from opsdesk.adapters.yaml_kb import YamlKb
from opsdesk.config import DOCTOR_SOURCES
from opsdesk.domain.ownership import ClientOwner, SelfOwner


def test_unmodeled_fields_cover_every_source_and_the_acme_data_has_none(kb):
    reports = kb.unmodeled_fields()
    assert list(reports) == list(DOCTOR_SOURCES)
    assert {name: r.unmodeled for name, r in reports.items() if r.unmodeled} == {}
    assert (reports["hours"].records, reports["clients"].records) == (11, 7)
    assert reports["self_profile"].records == 1
    # the raw keys the loader renames count as modeled, and what it fills in itself does not
    assert "client_ref" in reports["hours"].modeled and "owner" in reports["reminders"].modeled
    assert "slug" not in reports["clients"].modeled and "body" not in reports["clients"].modeled


def test_unmodeled_fields_skip_missing_and_unreadable_files(tmp_path):
    (tmp_path / "hours.yaml").write_text(
        "- {client_ref: c, date: 2026-11-01, hours: 1, extra_key: 1}\n"
        "- {client_ref: c, date: 2026-11-02, hours: 1}\n",
        encoding="utf-8",
    )
    (tmp_path / "tasks.yaml").write_text("- {broken: [\n", encoding="utf-8")
    reports = YamlKb(tmp_path, "acme", "acme.md").unmodeled_fields()
    assert list(reports) == ["hours"]  # the loaders report the unreadable and the missing
    assert reports["hours"].unmodeled == {"extra_key": 1} and reports["hours"].records == 2


def test_loads_every_entity_from_the_acme_data(kb):
    assert len(kb.clients()) == 7
    assert len(kb.engagements()) == 7
    assert len(kb.payments()) == 14
    assert len(kb.tasks()) == 16
    assert len(kb.hours()) == 11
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
    assert len(kb.reminders()) == 5
    assert len(kb.reminders(include_done=True)) == 6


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


def test_month_level_dates_load_for_started_and_log_entries(kb):
    harbor = next(e for e in kb.engagements() if e.id == "harbor-legal")
    assert str(harbor.started) == "2026-02" and not harbor.started.is_exact
    assert str(harbor.log[0].date) == "2026-02"


def test_undated_reminders_load_with_no_due(kb):
    undated = [r for r in kb.reminders() if r.due is None]
    assert [r.subject for r in undated] == ["Revisit the standard rate card some day"]


def test_error_messages_name_the_field_but_never_echo_the_value(tmp_path):
    (tmp_path / "tasks.yaml").write_text(
        "- {id: a, client_ref: c, title: ok, status: SECRET-CLIENT-DATA}\n", encoding="utf-8"
    )
    with pytest.raises(DataError) as caught:
        YamlKb(tmp_path, "acme", "acme.md").tasks()
    message = str(caught.value)
    assert "tasks.yaml entry 1" in message and "status" in message
    assert "SECRET-CLIENT-DATA" not in message


def test_hours_are_decimal(kb):
    assert sum(h.hours for h in kb.hours()) == Decimal("22.5")


def test_hours_flags_load_from_one_line_entries(kb):
    hours = kb.hours()
    assert sum(1 for h in hours if not h.billable) == 3
    assert sum(1 for h in hours if h.covered_by_retainer) == 2
    assert all(h.billable for h in hours if h.covered_by_retainer)


@pytest.mark.parametrize(
    ("ref", "flags", "field"),
    [
        ("c", "billable: false, covered_by_retainer: true", "covered_by_retainer"),
        ("acme", "billable: false, covered_by_retainer: true", "covered_by_retainer"),
        ("acme", "covered_by_retainer: true", "covered_by_retainer"),
        ("c", "billable: null", "billable"),
    ],
)
def test_hours_flags_that_cannot_be_counted_stop_the_file(tmp_path, ref, flags, field):
    (tmp_path / "hours.yaml").write_text(
        f"- {{client_ref: {ref}, date: 2026-11-01, hours: 1, note: SECRET-CLIENT-DATA}}\n"
        f"- {{client_ref: {ref}, date: 2026-11-02, hours: 2, {flags}, note: SECRET-CLIENT-DATA}}\n",
        encoding="utf-8",
    )
    with pytest.raises(DataError) as caught:
        YamlKb(tmp_path, "acme", "acme.md").hours()
    message = str(caught.value)
    assert "hours.yaml entry 2" in message and field in message
    assert "SECRET-CLIENT-DATA" not in message
