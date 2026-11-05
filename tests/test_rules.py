import pytest

from opsdesk.policy import Policy
from opsdesk.rules import RULES, check_rules

PAYMENTS = (
    "# header comment\n"
    "- {client_ref: a, date: 2026-06-03, amount: {amount: 1900, currency: ILS},"
    " confirmed: true, note: paid}\n"
    "- {client_ref: a, date: 2026-10-20, amount: {amount: 1900, currency: ILS},"
    " confirmed: false, note: expected}\n"
)
HOURS = (
    "- {client_ref: a, date: 2026-10-03, hours: 2.5, note: one}\n"
    "- {client_ref: a, date: 2026-10-17, hours: 3, note: two}\n"
)
LEADS = (
    "- id: l1\n  client_ref: a\n  stage: offer-sent\n  closed: null\n"
    "- id: l2\n  client_ref: b\n  stage: won\n  closed: 2026-09-01\n"
)


def run(rule, filename, old, new):
    policy = Policy.model_validate(
        {
            "agents": {"main": {"max_risk": "propose", "tools": ["x"]}},
            "rules": {rule: {"files": [filename]}},
        }
    )
    return check_rules(policy, filename, old, new)


def test_every_rule_name_in_the_registry_is_checked_below():
    assert set(RULES) == {
        "confirmed-payments-settled",
        "no-agent-receipts",
        "append-only",
        "leads-manual-close",
        "closed-tasks-append-only",
    }


# --- closed-tasks-append-only ------------------------------------------------------------------

TASKS = (
    '- id: t-1\n  title: "Open one"\n  status: open\n  notes: "first note"\n  done: null\n\n'
    '- id: t-2\n  title: "Closed one"\n  status: done\n  notes: "settled work"\n'
    '  done: "2026-09-10"\n\n'
    "- id: t-3\n  title: Another open\n  status: in-progress\n"
)


def closed_rule(new, old=TASKS):
    return run("closed-tasks-append-only", "tasks.yaml", old, new)


def test_appending_to_a_closed_tasks_notes_is_allowed():
    new = TASKS.replace('notes: "settled work"', 'notes: "settled work\n\n    Correction: x"')
    assert closed_rule(new) == []


def test_a_closed_task_with_no_notes_may_gain_some():
    old = TASKS.replace('  notes: "settled work"\n', "")
    new = old.replace('  done: "2026-09-10"', '  notes: "added"\n  done: "2026-09-10"')
    assert closed_rule(new, old) == []


@pytest.mark.parametrize(
    "change",
    [
        ("status: done", "status: open"),  # reopening
        ('title: "Closed one"', 'title: "Renamed"'),
        ('done: "2026-09-10"', 'done: "2026-09-11"'),
        ('notes: "settled work"', 'notes: "rewritten"'),  # not an append
        ('notes: "settled work"', 'notes: "settled"'),  # a truncation is not an append either
    ],
)
def test_changing_anything_else_on_a_closed_task_is_rejected_without_echoing_values(change):
    new = TASKS.replace(*change)
    [v] = closed_rule(new)
    assert v.rule == "closed-tasks-append-only" and "note" in v.reason
    for value in ("Renamed", "rewritten", "2026-09-11"):
        assert value not in v.reason


def test_deleting_a_closed_task_is_rejected():
    start = TASKS.index("- id: t-2")
    end = TASKS.index("- id: t-3")
    assert len(closed_rule(TASKS[:start] + TASKS[end:])) == 1


def test_open_tasks_may_change_freely_and_be_closed():
    assert closed_rule(TASKS.replace("status: open", "status: done")) == []
    assert closed_rule(TASKS.replace("Open one", "New title")) == []
    assert closed_rule(TASKS.replace("status: in-progress", "status: blocked")) == []


def test_a_new_task_may_be_added_already_closed():
    new = TASKS + "\n- id: t-4\n  title: New\n  status: done\n"
    assert closed_rule(new) == []


# --- no-agent-receipts -------------------------------------------------------------------------


def pay(amount, confirmed, note="n"):
    return (
        f"- {{client_ref: a, date: 2026-11, amount: {{amount: {amount}, currency: ILS}},"
        f" confirmed: {str(confirmed).lower()}, note: {note}}}\n"
    )


@pytest.mark.parametrize(
    "added",
    [
        pay(-100, True),  # a reversal
        pay(500, False),  # money expected, not received
        pay(-100, False),
    ],
)
def test_reversals_and_expected_entries_may_be_proposed(added):
    assert run("no-agent-receipts", "payments.yaml", PAYMENTS, PAYMENTS + added) == []


@pytest.mark.parametrize("added", [pay(9000, True), pay("0.01", True), pay(1900.5, True)])
def test_a_new_positive_confirmed_entry_is_rejected_without_echoing_values(added):
    [v] = run("no-agent-receipts", "payments.yaml", PAYMENTS, PAYMENTS + added)
    assert v.rule == "no-agent-receipts" and "manual" in v.reason
    assert "9000" not in v.reason and "1900" not in v.reason


def test_flipping_an_expected_payment_to_confirmed_is_rejected():
    new = PAYMENTS.replace("confirmed: false", "confirmed: true")
    [v] = run("no-agent-receipts", "payments.yaml", PAYMENTS, new)
    assert "1 entry" in v.reason


def test_confirming_several_at_once_counts_each():
    old = PAYMENTS + pay(700, False)
    new = old.replace("confirmed: false", "confirmed: true")
    [v] = run("no-agent-receipts", "payments.yaml", old, new)
    assert "2 entries" in v.reason


def test_a_confirmed_entry_with_an_unreadable_amount_cannot_be_verified_so_is_rejected():
    added = "- {client_ref: a, date: 2026-11, confirmed: true, note: n}\n"
    assert len(run("no-agent-receipts", "payments.yaml", PAYMENTS, PAYMENTS + added)) == 1


def test_leaving_existing_entries_alone_is_not_a_receipt():
    assert run("no-agent-receipts", "payments.yaml", PAYMENTS, PAYMENTS) == []
    reordered = "\n".join(reversed(PAYMENTS.strip().splitlines())) + "\n"
    assert run("no-agent-receipts", "payments.yaml", PAYMENTS, reordered) == []


# --- confirmed-payments-settled ----------------------------------------------------------------


def test_appending_a_correcting_payment_is_allowed():
    new = PAYMENTS + (
        "- {client_ref: a, date: 2026-11, amount: {amount: -100, currency: ILS},"
        " confirmed: true, note: fix}\n"
    )
    assert run("confirmed-payments-settled", "payments.yaml", PAYMENTS, new) == []


def test_confirming_an_expected_payment_is_allowed():
    new = PAYMENTS.replace("confirmed: false", "confirmed: true")
    assert run("confirmed-payments-settled", "payments.yaml", PAYMENTS, new) == []


def test_editing_a_confirmed_payment_is_rejected_without_echoing_values():
    new = PAYMENTS.replace("2026-06-03", "2026-06-04", 1)
    [v] = run("confirmed-payments-settled", "payments.yaml", PAYMENTS, new)
    assert v.rule == "confirmed-payments-settled" and v.file == "payments.yaml"
    assert "2026" not in v.reason and "1900" not in v.reason and "paid" not in v.reason


def test_removing_a_confirmed_payment_is_rejected():
    new = "\n".join(PAYMENTS.splitlines()[:1] + PAYMENTS.splitlines()[2:]) + "\n"
    assert len(run("confirmed-payments-settled", "payments.yaml", PAYMENTS, new)) == 1


def test_unconfirming_a_confirmed_payment_is_rejected():
    new = PAYMENTS.replace("confirmed: true", "confirmed: false")
    assert len(run("confirmed-payments-settled", "payments.yaml", PAYMENTS, new)) == 1


def test_editing_an_unconfirmed_payment_is_allowed():
    new = PAYMENTS.replace("2026-10-20", "2026-10-27")
    assert run("confirmed-payments-settled", "payments.yaml", PAYMENTS, new) == []


# --- append-only -------------------------------------------------------------------------------


def test_appending_to_a_log_is_allowed():
    new = HOURS + "- {client_ref: a, date: 2026-10-20, hours: 1, note: three}\n"
    assert run("append-only", "hours.yaml", HOURS, new) == []


@pytest.mark.parametrize(
    "new",
    [
        HOURS.replace("2.5", "3.5"),  # edit
        HOURS.splitlines(keepends=True)[1],  # delete the first line
        "# note\n" + HOURS,  # insert before existing content
    ],
)
def test_any_change_to_existing_log_content_is_rejected(new):
    [v] = run("append-only", "hours.yaml", HOURS, new)
    assert v.rule == "append-only" and "3.5" not in v.reason


def test_a_file_without_a_trailing_newline_can_still_be_appended():
    old = HOURS.rstrip("\n")
    new = old + "\n- {client_ref: a, date: 2026-10-20, hours: 1, note: three}\n"
    assert run("append-only", "hours.yaml", old, new) == []


# --- leads-manual-close ------------------------------------------------------------------------


def test_editing_an_open_lead_without_closing_it_is_allowed():
    new = LEADS.replace("offer-sent", "negotiating")
    assert run("leads-manual-close", "leads.yaml", LEADS, new) == []


@pytest.mark.parametrize(
    "new",
    [
        LEADS.replace("stage: offer-sent", "stage: won"),
        LEADS.replace("stage: offer-sent", "stage: lost"),
        LEADS.replace(
            "stage: offer-sent\n  closed: null", "stage: offer-sent\n  closed: 2026-11-05"
        ),
        LEADS + "- id: l3\n  client_ref: c\n  stage: lost\n  closed: 2026-11-05\n",  # born closed
    ],
)
def test_closing_a_lead_is_rejected(new):
    [v] = run("leads-manual-close", "leads.yaml", LEADS, new)
    assert v.rule == "leads-manual-close"


def test_an_already_closed_lead_staying_closed_is_not_a_violation():
    new = LEADS + "- id: l3\n  client_ref: c\n  stage: dormant\n  closed: null\n"
    assert run("leads-manual-close", "leads.yaml", LEADS, new) == []


# --- plumbing ----------------------------------------------------------------------------------


def test_rules_only_apply_to_the_files_they_are_configured_for():
    assert run("append-only", "hours.yaml", HOURS, "garbage") != []
    assert (
        check_rules(
            Policy.model_validate(
                {
                    "agents": {"main": {"max_risk": "read", "tools": ["x"]}},
                    "rules": {"append-only": {"files": ["hours.yaml"]}},
                }
            ),
            "tasks.yaml",
            "a",
            "b",
        )
        == []
    )


def test_unparseable_new_content_is_a_violation_for_structural_rules():
    [v] = run("confirmed-payments-settled", "payments.yaml", PAYMENTS, "- {unclosed\n")
    assert "valid YAML" in v.reason


def test_a_non_list_document_is_a_violation_for_structural_rules():
    [v] = run("confirmed-payments-settled", "payments.yaml", PAYMENTS, "key: value\n")
    assert "list" in v.reason
