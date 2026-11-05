"""The human-only path for recording money received (`opsdesk proposals confirm-payment`)."""

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from opsdesk import cli
from opsdesk.adapters.yaml_kb import YamlKb
from opsdesk.app import human_service
from opsdesk.confirm import ConfirmError, list_expected, propose_confirmation
from opsdesk.proposals import ProposalError, ProposalService, ProposalStore
from opsdesk.yaml_edit import edit_entry_at

CONFIG_YAML = """\
data_dir: data
proposals_dir: proposals
self_entity: {slug: acme-internal, profile: acme-internal.md}
policy:
  agents:
    main: {max_risk: propose, tools: [propose_task_update]}
  rules:
    confirmed-payments-settled: {files: [payments.yaml]}
    no-agent-receipts: {files: [payments.yaml]}
"""

BLOCK_PAYMENTS = """\
# ledger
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
  date: 2026-10-20
  amount:
    amount: 1500
    currency: ILS
  confirmed: false
  note: October retainer
"""


def tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(root).as_posix().encode() + p.read_bytes())
    return h.hexdigest()


@pytest.fixture()
def desk(acme_config, tmp_path):
    shutil.copytree(acme_config.data_dir, tmp_path / "data")
    (tmp_path / "ops-desk.config.yaml").write_text(CONFIG_YAML, encoding="utf-8")
    from opsdesk.config import load_config

    config = load_config(tmp_path / "ops-desk.config.yaml")
    kb = YamlKb.from_config(config)
    return config, kb, human_service(config), tmp_path


def payments_text(config):
    return (config.data_dir / "payments.yaml").read_bytes().decode("utf-8")


def changed(diff, sign):
    return [ln for ln in diff.splitlines() if ln.startswith(sign) and not ln.startswith(sign * 3)]


# --- listing -----------------------------------------------------------------------------------


def test_expected_payments_are_listed_with_their_position_in_the_file(desk):
    config, _, _, _ = desk
    text = payments_text(config)
    expected = list_expected(text)
    entries = yaml.safe_load(text)
    assert len(expected) == 2
    for item in expected:
        assert entries[item.number - 1]["confirmed"] is False
        assert entries[item.number - 1]["client_ref"] == item.client
    assert {e.client for e in expected} == {"brightside-bakery", "northwind-fitness"}


# --- filing a confirmation ---------------------------------------------------------------------


def test_confirming_flips_exactly_that_payment_and_changes_no_data(desk):
    config, kb, service, tmp = desk
    before = tree_hash(config.data_dir)
    number = list_expected(payments_text(config))[0].number
    p = propose_confirmation(kb, service, number)
    assert len(changed(p.diff, "-")) == 1 and len(changed(p.diff, "+")) == 1
    assert "confirmed: true" in changed(p.diff, "+")[0]
    assert p.tool == "human:confirm-payment" and p.file == "payments.yaml"
    assert tree_hash(config.data_dir) == before  # filed, not applied


def test_the_human_path_keeps_the_settled_rule_but_drops_the_agent_only_rule(desk):
    config, kb, service, _ = desk
    p = propose_confirmation(kb, service, list_expected(payments_text(config))[0].number)
    assert "confirmed-payments-settled" in p.rules_checked
    assert "no-agent-receipts" not in p.rules_checked


def test_the_same_change_is_still_refused_when_an_agent_makes_it(desk):
    config, kb, _, tmp = desk
    text = payments_text(config)
    number = list_expected(text)[0].number
    new_text = edit_entry_at(text, number, {"confirmed": True})
    agent_service = ProposalService(
        config.data_dir,
        ProposalStore(tmp / "agent-proposals"),
        config.policy,  # the full policy, including no-agent-receipts
        editable={"payments.yaml"},
    )
    with pytest.raises(ProposalError, match="no-agent-receipts"):
        agent_service.propose("propose_payment_correction", "payments.yaml", new_text, "r")


def test_the_date_the_money_arrived_can_be_recorded(desk):
    config, kb, service, _ = desk
    first, second = list_expected(payments_text(config))
    p = propose_confirmation(kb, service, first.number, received="2026-10-22")
    assert any("2026-10-22" in ln for ln in changed(p.diff, "+"))
    service.store.discard(p.id)
    p = propose_confirmation(kb, service, second.number, received="2026-12")
    assert any("2026-12" in ln for ln in changed(p.diff, "+"))


@pytest.mark.parametrize("bad", ["yesterday", "2026-13-01", "2026-13", "22/10/2026"])
def test_an_invalid_received_date_is_refused(desk, bad):
    config, kb, service, _ = desk
    number = list_expected(payments_text(config))[0].number
    with pytest.raises(ConfirmError, match="date"):
        propose_confirmation(kb, service, number, received=bad)
    assert service.store.list() == []


def test_already_confirmed_and_out_of_range_payments_are_refused(desk):
    config, kb, service, _ = desk
    entries = yaml.safe_load(payments_text(config))
    confirmed_number = next(i for i, e in enumerate(entries, 1) if e["confirmed"] is True)
    with pytest.raises(ConfirmError, match="already confirmed"):
        propose_confirmation(kb, service, confirmed_number)
    for number in (0, len(entries) + 1):
        with pytest.raises(ConfirmError, match="no payment number"):
            propose_confirmation(kb, service, number)
    assert service.store.list() == []


def test_a_second_confirmation_waits_for_the_first(desk):
    config, kb, service, _ = desk
    first, second = list_expected(payments_text(config))
    p = propose_confirmation(kb, service, first.number)
    with pytest.raises(ConfirmError, match="pending") as exc:
        propose_confirmation(kb, service, second.number)
    assert p.id in str(exc.value)


def test_it_works_on_a_block_style_file(desk):
    config, kb, service, _ = desk
    (config.data_dir / "payments.yaml").write_bytes(BLOCK_PAYMENTS.encode("utf-8"))
    [item] = list_expected(payments_text(config))
    p = propose_confirmation(kb, service, item.number, received="2026-10-21")
    assert [ln[1:] for ln in changed(p.diff, "-")] == ["  date: 2026-10-20", "  confirmed: false"]
    assert [ln[1:] for ln in changed(p.diff, "+")] == ["  date: 2026-10-21", "  confirmed: true"]


@pytest.mark.skipif(shutil.which("git") is None, reason="git not available")
def test_an_applied_confirmation_loads_and_counts_one_more_confirmed(desk):
    config, kb, service, _ = desk
    before = sum(1 for p in kb.payments() if p.confirmed)
    p = propose_confirmation(kb, service, list_expected(payments_text(config))[0].number)
    patch = service.store.dir / f"{p.id}.patch"
    subprocess.run(
        ["git", "-c", "core.autocrlf=false", "apply", str(patch)],
        cwd=config.data_dir,
        check=True,
        capture_output=True,
    )
    assert sum(1 for p in kb.payments() if p.confirmed) == before + 1
    assert len(list_expected(payments_text(config))) == 1


# --- the command -------------------------------------------------------------------------------


def run_cli(tmp, *args):
    return cli.main(
        ["proposals", "confirm-payment", "--config", str(tmp / "ops-desk.config.yaml"), *args]
    )


def test_the_command_without_a_number_lists_the_expected_payments(desk, capsys):
    _, _, _, tmp = desk
    assert run_cli(tmp) == 0
    out = capsys.readouterr().out
    assert "brightside-bakery" in out and "northwind-fitness" in out
    assert "confirm-payment <number>" in out


def test_the_command_with_a_number_files_a_proposal_and_points_to_the_review(desk, capsys):
    config, _, _, tmp = desk
    number = list_expected(payments_text(config))[0].number
    before = tree_hash(config.data_dir)
    assert run_cli(tmp, str(number), "--received", "2026-10-22") == 0
    out = capsys.readouterr().out
    assert "Filed proposal" in out and "proposals show" in out
    assert tree_hash(config.data_dir) == before
    assert len(ProposalStore(config.proposals_dir).list()) == 1


def test_the_command_reports_problems_and_files_nothing(desk, capsys):
    config, _, _, tmp = desk
    assert run_cli(tmp, "999") == 1
    assert "no payment number" in capsys.readouterr().err
    assert ProposalStore(config.proposals_dir).list() == []


def test_the_agent_tool_tells_the_model_the_user_has_a_command_for_receipts():
    from opsdesk.tools.propose import (
        PaymentCorrectionArgs,  # noqa: F401  (import check)
        build_propose_tools,
    )

    class _KB:  # the description does not need data
        root = Path(".")
        self_slug = "x"

    class _Service:
        pass

    tool = next(
        t for t in build_propose_tools(_KB(), _Service()) if t.name == "propose_payment_correction"
    )
    assert "confirm-payment" in tool.description
