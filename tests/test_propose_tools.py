import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

from opsdesk.adapters.yaml_kb import YamlKb
from opsdesk.gateway import PolicyGateway
from opsdesk.policy import Policy
from opsdesk.proposals import ProposalService, ProposalStore
from opsdesk.tools.propose import build_propose_tools
from opsdesk.tools.registry import ToolRegistry

POLICY = {
    "agents": {
        "main": {
            "max_risk": "propose",
            "tools": ["propose_task_update", "propose_payment_correction"],
        }
    },
    "rules": {
        "confirmed-payments-settled": {"files": ["payments.yaml"]},
        "no-agent-receipts": {"files": ["payments.yaml"]},
        "append-only": {"files": ["hours.yaml"]},
    },
}


def tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(root).as_posix().encode() + p.read_bytes())
    return h.hexdigest()


@pytest.fixture()
def world(acme_config, tmp_path):
    """A scratch copy of the Acme data, a KB over it, and the registry of propose tools."""
    data = tmp_path / "data"
    shutil.copytree(acme_config.data_dir, data)
    kb = YamlKb(data, acme_config.self_entity.slug, acme_config.self_entity.profile)
    service = ProposalService(
        data,
        ProposalStore(tmp_path / "proposals"),
        Policy.model_validate(POLICY),
        editable={"tasks.yaml", "payments.yaml"},
    )
    registry = ToolRegistry()
    for tool in build_propose_tools(kb, service):
        registry.register(tool)
    return data, kb, service, registry


def call(registry, name, args):
    return registry.execute(name, args, agent="main")


def changed_lines(diff, sign):
    return [ln for ln in diff.splitlines() if ln.startswith(sign) and not ln.startswith(sign * 3)]


def test_all_the_tools_are_in_the_propose_tier(world):
    _, _, _, registry = world
    assert {registry.get(n).risk for n in registry.names()} == {"propose"}
    assert set(registry.names()) == {
        "propose_task_update",
        "propose_task_updates",
        "propose_payment_correction",
    }


# --- the closed-task rule, through the tool ------------------------------------------------------


@pytest.fixture()
def strict_world(acme_config, tmp_path):
    """Like `world`, with the deployment's closed-tasks rule switched on."""
    data = tmp_path / "data"
    shutil.copytree(acme_config.data_dir, data)
    kb = YamlKb(data, acme_config.self_entity.slug, acme_config.self_entity.profile)
    policy = {
        **POLICY,
        "rules": {**POLICY["rules"], "closed-tasks-append-only": {"files": ["tasks.yaml"]}},
    }
    service = ProposalService(
        data,
        ProposalStore(tmp_path / "proposals"),
        Policy.model_validate(policy),
        editable={"tasks.yaml", "payments.yaml"},
    )
    registry = ToolRegistry()
    for tool in build_propose_tools(kb, service):
        registry.register(tool)
    return data, kb, service, registry


def test_a_done_task_cannot_be_reopened_or_edited_but_can_get_a_note(strict_world):
    _, _, service, registry = strict_world
    reopen = call(
        registry,
        "propose_task_update",
        {"task_id": "northwind-fitness-3", "status": "open", "rationale": "r"},
    )
    assert reopen.outcome == "error" and "closed-tasks-append-only" in reopen.error
    assert "append" in reopen.error  # tells the model what it may do instead
    assert service.store.list() == []
    note = call(
        registry,
        "propose_task_update",
        {"task_id": "northwind-fitness-3", "append_note": "Correction: x", "rationale": "r"},
    )
    assert note.ok, note.error


# --- propose_task_update -----------------------------------------------------------------------


def test_a_task_update_changes_exactly_one_line_and_leaves_the_data_alone(world):
    data, _, service, registry = world
    before = tree_hash(data)
    result = call(
        registry,
        "propose_task_update",
        {"task_id": "brightside-bakery-1", "status": "in-progress", "rationale": "started"},
    )
    assert result.ok, result.error
    [stored] = service.store.list()
    assert stored.id == result.data["proposal_id"]
    assert len(changed_lines(stored.diff, "-")) == 1 and len(changed_lines(stored.diff, "+")) == 1
    assert "status: in-progress" in changed_lines(stored.diff, "+")[0]
    assert "applied" in result.data["status"] and "not" in result.data["status"]
    assert tree_hash(data) == before


def test_marking_done_needs_a_done_date_and_sets_it(world):
    _, _, service, registry = world
    missing = call(
        registry,
        "propose_task_update",
        {"task_id": "brightside-bakery-1", "status": "done", "rationale": "r"},
    )
    assert missing.outcome == "error" and "done" in missing.error
    ok = call(
        registry,
        "propose_task_update",
        {
            "task_id": "brightside-bakery-1",
            "status": "done",
            "done": "2026-11-05",
            "rationale": "r",
        },
    )
    assert ok.ok
    assert "done: 2026-11-05" in changed_lines(service.store.list()[0].diff, "+")[0]


def test_reopening_a_task_clears_its_done_date(world):
    _, _, service, registry = world
    result = call(
        registry,
        "propose_task_update",
        {"task_id": "northwind-fitness-3", "status": "open", "rationale": "reopened"},
    )
    assert result.ok, result.error
    added = changed_lines(service.store.list()[0].diff, "+")[0]
    assert "status: open" in added and "done: null" in added


@pytest.mark.parametrize(
    "args, fragment",
    [
        ({"task_id": "nope-1", "status": "open"}, "Unknown task"),
        ({"task_id": "brightside-bakery-1"}, "at least one"),
        ({"task_id": "brightside-bakery-1", "status": "waiting"}, "status"),
        ({"task_id": "brightside-bakery-1", "done": "11/05/2026"}, "done"),
        ({"task_id": "brightside-bakery-1", "status": "open", "done": "2026-11-05"}, "done"),
    ],
)
def test_bad_task_updates_are_rejected_without_filing_anything(world, args, fragment):
    _, _, service, registry = world
    result = call(registry, "propose_task_update", {**args, "rationale": "r"})
    assert result.outcome == "error" and fragment in result.error
    assert service.store.list() == []


def test_a_task_on_an_unsupported_line_is_reported_as_such_not_as_unknown(world):
    data, _, service, registry = world
    path = data / "tasks.yaml"
    text = path.read_text(encoding="utf-8")
    first = text.splitlines()[0]
    path.write_text(text.replace(first, first + "  # keep this", 1), encoding="utf-8", newline="")
    commented = call(
        registry,
        "propose_task_update",
        {"task_id": "brightside-bakery-1", "status": "in-progress", "rationale": "r"},
    )
    assert commented.outcome == "error" and "by hand" in commented.error
    assert "Unknown task" not in commented.error
    missing = call(
        registry, "propose_task_update", {"task_id": "nope-1", "status": "open", "rationale": "r"}
    )
    assert "Unknown task" in missing.error
    assert service.store.list() == []


def test_the_old_notes_argument_is_gone(world):
    _, _, service, registry = world
    result = call(
        registry,
        "propose_task_update",
        {"task_id": "brightside-bakery-2", "notes": "", "rationale": "r"},
    )
    assert result.outcome == "error" and "Invalid arguments" in result.error
    assert service.store.list() == []


def test_a_note_is_appended_never_replaced(world):
    _, _, service, registry = world
    result = call(
        registry,
        "propose_task_update",
        {"task_id": "brightside-bakery-2", "append_note": "Called the host.", "rationale": "r"},
    )
    assert result.ok, result.error
    added = changed_lines(service.store.list()[0].diff, "+")[0]
    assert "Expires mid-November." in added and "Called the host." in added


# --- block-style files: the layout real data uses ----------------------------------------------

BLOCK_TASKS = """\
# studio tasks

- id: blk-1
  client_ref: brightside-bakery
  title: Block task one
  status: open
  blocked_by: null
  created: 2026-10-01
  done: null
  notes: |
    PLAN: first
    Steps: a, b
    # not a comment

    NEXT: c

- id: blk-2
  client_ref: acme-internal
  title: Block task two
  status: in-progress
  notes: >
    folded
    text
"""


@pytest.fixture()
def block_world(world):
    data, kb, service, registry = world
    (data / "tasks.yaml").write_bytes(BLOCK_TASKS.replace("\n", "\r\n").encode("utf-8"))
    return data, kb, service, registry


def test_a_block_style_task_can_be_updated_with_only_its_lines_changed(block_world):
    data, kb, service, registry = block_world
    result = call(
        registry,
        "propose_task_update",
        {
            "task_id": "blk-1",
            "status": "done",
            "done": "2026-11-05",
            "append_note": "Shipped.\nVerified: yes",
            "rationale": "finished",
        },
    )
    assert result.ok, result.error
    [stored] = service.store.list()
    assert [ln[1:] for ln in changed_lines(stored.diff, "-")] == [
        "  status: open",
        "  done: null",
    ]
    assert not any("NEXT: c" in ln for ln in changed_lines(stored.diff, "-"))
    # every content line of the patch keeps the file's CRLF (the ---/+++ headers are plain LF)
    content = [
        ln
        for ln in stored.diff.split("\n")[:-1]
        if ln[:1] in " +-" and ln[:3] not in ("---", "+++")
    ]
    assert content and all(ln.endswith("\r") for ln in content)


@pytest.mark.skipif(shutil.which("git") is None, reason="git not available")
def test_an_applied_block_style_update_loads_and_keeps_every_other_task(block_world):
    data, kb, service, registry = block_world
    result = call(
        registry,
        "propose_task_update",
        {"task_id": "blk-2", "append_note": "More.", "status": "blocked", "rationale": "r"},
    )
    assert result.ok, result.error
    patch = service.store.dir / f"{result.data['proposal_id']}.patch"
    subprocess.run(["git", "apply", str(patch)], cwd=data, check=True, capture_output=True)
    tasks = {t.id: t for t in kb.tasks()}
    assert tasks["blk-2"].status == "blocked" and "More." in tasks["blk-2"].notes
    assert tasks["blk-2"].notes.startswith("folded text")
    assert tasks["blk-1"].notes.startswith("PLAN: first")  # untouched neighbour


# --- propose_task_updates: several tasks, one diff -----------------------------------------------


def test_several_tasks_are_updated_in_one_proposal(world):
    _, _, service, registry = world
    result = call(
        registry,
        "propose_task_updates",
        {
            "updates": [
                {"task_id": "brightside-bakery-1", "status": "in-progress"},
                {"task_id": "harbor-legal-1", "append_note": "Asked the client."},
                {"task_id": "oak-and-ivy-studio-1", "status": "blocked", "blocked_by": "design"},
            ],
            "rationale": "weekly triage",
        },
    )
    assert result.ok, result.error
    [stored] = service.store.list()
    assert len(changed_lines(stored.diff, "-")) == 3 and len(changed_lines(stored.diff, "+")) == 3
    assert stored.rationale == "weekly triage"


@pytest.mark.parametrize(
    "updates, fragment",
    [
        ([{"task_id": "nope-1", "status": "open"}], "Unknown task"),
        (
            [
                {"task_id": "brightside-bakery-1", "status": "open"},
                {"task_id": "brightside-bakery-1", "status": "blocked"},
            ],
            "once",
        ),
        ([{"task_id": "brightside-bakery-1", "status": "done"}], "done date"),
        ([{"task_id": "brightside-bakery-1"}], "at least one"),
    ],
)
def test_a_bad_item_rejects_the_whole_batch_and_says_which(world, updates, fragment):
    _, _, service, registry = world
    good = {"task_id": "harbor-legal-1", "status": "in-progress"}
    result = call(registry, "propose_task_updates", {"updates": [good, *updates], "rationale": "r"})
    assert result.outcome == "error" and fragment in result.error
    assert service.store.list() == []


def test_the_batch_size_is_bounded(world):
    _, _, _, registry = world
    assert (
        call(registry, "propose_task_updates", {"updates": [], "rationale": "r"}).outcome == "error"
    )
    many = [{"task_id": f"t-{i}", "status": "open"} for i in range(11)]
    assert (
        call(registry, "propose_task_updates", {"updates": many, "rationale": "r"}).outcome
        == "error"
    )


def test_a_second_proposal_on_the_same_file_is_refused_through_the_tools(world):
    _, _, service, registry = world
    first = call(
        registry,
        "propose_task_update",
        {"task_id": "brightside-bakery-1", "status": "in-progress", "rationale": "r"},
    )
    second = call(
        registry,
        "propose_task_update",
        {"task_id": "harbor-legal-1", "status": "in-progress", "rationale": "r"},
    )
    assert first.ok and second.outcome == "error"
    assert first.data["proposal_id"] in second.error and "discard" in second.error
    assert len(service.store.list()) == 1


# --- propose_payment_correction ----------------------------------------------------------------

PAY = {
    "client": "northwind-fitness",
    "engagement_id": "northwind-fitness-retainer",
    "date": "2026-11-05",
    "amount": "-1500",
    "currency": "ILS",
    "confirmed": True,
    "note": "Reverses the October retainer entered twice",
    "rationale": "double entry",
}


def test_a_payment_correction_is_appended_and_leaves_existing_lines_untouched(world):
    data, kb, service, registry = world
    before = tree_hash(data)
    result = call(registry, "propose_payment_correction", PAY)
    assert result.ok, result.error
    [stored] = service.store.list()
    assert changed_lines(stored.diff, "-") == [] and len(changed_lines(stored.diff, "+")) == 1
    added = changed_lines(stored.diff, "+")[0]
    assert "client_ref: northwind-fitness" in added and "amount: -1500" in added
    assert "confirmed-payments-settled" in stored.rules_checked
    assert tree_hash(data) == before


@pytest.mark.skipif(shutil.which("git") is None, reason="git not available")
def test_an_applied_correction_loads_through_the_real_loader(world):
    data, kb, service, registry = world
    result = call(registry, "propose_payment_correction", PAY)
    patch = service.store.dir / f"{result.data['proposal_id']}.patch"
    subprocess.run(["git", "apply", str(patch)], cwd=data, check=True, capture_output=True)
    last = kb.payments()[-1]
    assert str(last.amount.amount) == "-1500" and last.amount.currency == "ILS"
    assert last.confirmed is True and last.client.slug == "northwind-fitness"


def test_recording_money_received_is_refused_and_files_nothing(world):
    _, _, service, registry = world
    result = call(
        registry, "propose_payment_correction", {**PAY, "amount": "9000", "confirmed": True}
    )
    assert result.outcome == "error" and "no-agent-receipts" in result.error
    assert "9000" not in result.error
    assert service.store.list() == []


def test_an_expected_positive_entry_may_be_proposed(world):
    _, _, _, registry = world
    assert call(
        registry, "propose_payment_correction", {**PAY, "amount": "1500", "confirmed": False}
    ).ok


def test_a_month_level_date_is_accepted(world):
    _, _, _, registry = world
    assert call(registry, "propose_payment_correction", {**PAY, "date": "2026-11"}).ok


@pytest.mark.parametrize(
    "patch, fragment",
    [
        ({"client": "nobody"}, "Unknown client"),
        ({"client": "acme-internal"}, "business itself"),
        ({"engagement_id": "no-such-engagement"}, "Unknown engagement"),
        ({"engagement_id": "brightside-bakery"}, "does not belong"),  # another client's deal
        ({"amount": "lots"}, "amount"),
        ({"amount": "12.345"}, "amount"),
        ({"currency": "shekels"}, "currency"),
        ({"date": "yesterday"}, "date"),
        ({"note": ""}, "note"),
    ],
)
def test_bad_payment_corrections_are_rejected_without_filing_anything(world, patch, fragment):
    _, _, service, registry = world
    result = call(registry, "propose_payment_correction", {**PAY, **patch})
    assert result.outcome == "error" and fragment in result.error
    assert service.store.list() == []


def test_a_payment_correction_without_an_engagement_is_allowed(world):
    _, _, _, registry = world
    assert call(registry, "propose_payment_correction", {**PAY, "engagement_id": None}).ok


def test_a_multi_line_payment_note_still_files_exactly_one_line(world):
    _, _, service, registry = world
    result = call(
        registry,
        "propose_payment_correction",
        {**PAY, "note": "line one\n\nline two"},
    )
    assert result.ok, result.error
    assert len(changed_lines(service.store.list()[0].diff, "+")) == 1


def test_a_quoted_note_survives_into_valid_yaml(world):
    _, _, service, registry = world
    note = 'Reverses "double" entry: see {invoice}, it\'s a #fix'
    assert call(registry, "propose_payment_correction", {**PAY, "note": note}).ok


# --- a payment entry is written in the style of the file it joins -------------------------------

BLOCK_PAYMENTS = """\
# payments ledger

- client_ref: brightside-bakery
  engagement_id: brightside-bakery
  date: 2026-06-03
  amount:
    amount: 1900
    currency: ILS
  confirmed: true
  note: "month 1/6"

# october
- client_ref: northwind-fitness
  engagement_id: northwind-fitness-retainer
  date: 2026-10-05
  amount:
    amount: 1500
    currency: ILS
  confirmed: true
  note: October retainer
"""

EXPECTED_BLOCK_ENTRY = [
    "",
    "- client_ref: northwind-fitness",
    "  engagement_id: northwind-fitness-retainer",
    "  date: 2026-11-05",
    "  amount:",
    "    amount: -1500",
    "    currency: ILS",
    "  confirmed: true",
    "  note: Reverses the October retainer entered twice",
]


def use_payments(world, text):
    data = world[0]
    (data / "payments.yaml").write_bytes(text.encode("utf-8"))


def added_lines(service):
    return [ln[1:].rstrip("\r") for ln in changed_lines(service.store.list()[0].diff, "+")]


def test_a_block_file_gets_a_block_entry_with_the_same_layout(world):
    use_payments(world, BLOCK_PAYMENTS)
    result = call(world[3], "propose_payment_correction", PAY)
    assert result.ok, result.error
    assert added_lines(world[2]) == EXPECTED_BLOCK_ENTRY


def test_an_inline_amount_style_is_copied(world):
    text = BLOCK_PAYMENTS.replace(
        "  amount:\n    amount: 1500\n    currency: ILS\n",
        "  amount: {amount: 1500, currency: ILS}\n",
    )
    use_payments(world, text)
    assert call(world[3], "propose_payment_correction", PAY).ok
    assert "  amount: {amount: -1500, currency: ILS}" in added_lines(world[2])


def test_key_order_follows_the_files_last_entry(world):
    text = BLOCK_PAYMENTS.replace(
        "- client_ref: northwind-fitness\n  engagement_id: northwind-fitness-retainer\n"
        "  date: 2026-10-05\n",
        "- date: 2026-10-05\n  client_ref: northwind-fitness\n"
        "  engagement_id: northwind-fitness-retainer\n",
    )
    use_payments(world, text)
    assert call(world[3], "propose_payment_correction", PAY).ok
    added = added_lines(world[2])
    assert added[1:4] == [
        "- date: 2026-11-05",
        "  client_ref: northwind-fitness",
        "  engagement_id: northwind-fitness-retainer",
    ]


def test_engagement_id_is_left_out_when_neither_the_file_nor_the_entry_uses_it(world):
    text = BLOCK_PAYMENTS.replace("  engagement_id: northwind-fitness-retainer\n", "")
    use_payments(world, text)
    assert call(world[3], "propose_payment_correction", {**PAY, "engagement_id": None}).ok
    assert not any("engagement_id" in ln for ln in added_lines(world[2]))


def test_engagement_id_is_placed_after_client_ref_when_the_file_lacks_it(world):
    text = BLOCK_PAYMENTS.replace("  engagement_id: northwind-fitness-retainer\n", "")
    use_payments(world, text)
    assert call(world[3], "propose_payment_correction", PAY).ok
    assert added_lines(world[2])[1:3] == [
        "- client_ref: northwind-fitness",
        "  engagement_id: northwind-fitness-retainer",
    ]


def test_the_blank_line_gap_between_entries_is_copied(world):
    text = BLOCK_PAYMENTS.replace("\n# october\n", "\n\n# october\n")  # two blank lines
    use_payments(world, text)
    assert call(world[3], "propose_payment_correction", PAY).ok
    assert added_lines(world[2])[:2] == ["", ""]
    use_payments(world, text + "\n")  # the file already ends with one blank line
    assert call(world[3], "propose_payment_correction", {**PAY, "amount": "-1"}).ok
    newest = max(world[2].store.list(), key=lambda p: p.created + p.id)
    assert newest.diff.count("\n+\n") == 1 and "-1" in newest.diff


def test_a_crlf_block_file_stays_crlf(world):
    use_payments(world, BLOCK_PAYMENTS.replace("\n", "\r\n"))
    assert call(world[3], "propose_payment_correction", PAY).ok
    diff = world[2].store.list()[0].diff
    content = [
        ln for ln in diff.split("\n")[:-1] if ln[:1] in " +-" and ln[:3] not in ("---", "+++")
    ]
    assert content and all(ln.endswith("\r") for ln in content)


def test_an_empty_payments_file_falls_back_to_a_one_line_entry(world):
    use_payments(world, "")
    assert call(world[3], "propose_payment_correction", PAY).ok
    assert added_lines(world[2])[0].startswith("- {client_ref: northwind-fitness")


@pytest.mark.skipif(shutil.which("git") is None, reason="git not available")
def test_an_applied_block_correction_loads_with_its_values(world):
    data, kb, service, registry = world
    use_payments(world, BLOCK_PAYMENTS)
    result = call(registry, "propose_payment_correction", PAY)
    patch = service.store.dir / f"{result.data['proposal_id']}.patch"
    subprocess.run(["git", "apply", str(patch)], cwd=data, check=True, capture_output=True)
    last = kb.payments()[-1]
    assert str(last.amount.amount) == "-1500" and last.amount.currency == "ILS"
    assert last.confirmed is True and last.client.slug == "northwind-fitness"
    assert last.engagement_id == "northwind-fitness-retainer"
    assert len(kb.payments()) == 3


# --- policy gating -----------------------------------------------------------------------------


def test_a_read_only_policy_cannot_reach_the_propose_tools(world):
    _, _, service, registry = world
    gate = PolicyGateway(Policy.read_only("main", ["list_clients"]))
    result = registry.execute(
        "propose_task_update",
        {
            "task_id": "brightside-bakery-1",
            "status": "done",
            "done": "2026-11-05",
            "rationale": "r",
        },
        agent="main",
        gateway=gate,
    )
    assert result.outcome == "denied" and service.store.list() == []


def test_a_propose_ceiling_with_the_tool_listed_allows_it(world):
    _, _, service, registry = world
    gate = PolicyGateway(Policy.model_validate(POLICY))
    result = registry.execute(
        "propose_task_update",
        {"task_id": "brightside-bakery-1", "status": "in-progress", "rationale": "r"},
        agent="main",
        gateway=gate,
    )
    assert result.ok and len(service.store.list()) == 1


@pytest.mark.parametrize(
    "tool, args, field",
    [
        ("propose_task_update", {"task_id": "brightside-bakery-1", "status": "open"}, "rationale"),
        (
            "propose_task_update",
            {"task_id": "brightside-bakery-1", "append_note": "n"},
            "append_note",
        ),
        (
            "propose_task_update",
            {"task_id": "brightside-bakery-2", "blocked_by": "b"},
            "blocked_by",
        ),
        (
            "propose_payment_correction",
            {
                "client": "northwind-fitness",
                "date": "2026-11-05",
                "amount": "-1",
                "currency": "ILS",
                "confirmed": True,
                "note": "n",
            },
            "note",
        ),
        (
            "propose_payment_correction",
            {
                "client": "northwind-fitness",
                "date": "2026-11-05",
                "amount": "-1",
                "currency": "ILS",
                "confirmed": True,
                "note": "n",
            },
            "rationale",
        ),
    ],
)
def test_free_text_arguments_have_a_length_cap(world, tool, args, field):
    """A fooled model must not be able to push megabytes of text into a proposal or the data."""
    _, _, service, registry = world
    args = {"rationale": "r", **args, field: "x" * 5001}
    result = call(registry, tool, args)
    assert result.outcome == "error" and field in result.error
    assert service.store.list() == []
