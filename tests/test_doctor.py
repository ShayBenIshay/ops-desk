import hashlib
import shutil
from pathlib import Path

import pytest
import yaml

from opsdesk import cli
from opsdesk.doctor import run_doctor
from opsdesk.policy import Policy

# Text that exists only as record contents. A doctor report may name counts and ids, never these.
PRIVATE_BITS = ["Renew SSL certificate", "month 1/6", "Lior", "Hourly development work", "Lakeside"]


def tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(root).as_posix().encode() + p.read_bytes())
    return h.hexdigest()


@pytest.fixture()
def desk(acme_config, tmp_path):
    data = tmp_path / "data"
    shutil.copytree(acme_config.data_dir, data)
    config = acme_config.model_copy(
        update={"data_dir": data, "proposals_dir": tmp_path / "proposals"}
    )
    return config, data


def report(config):
    lines, ok = run_doctor(config)
    return "\n".join(lines), ok


def test_a_healthy_deployment_reports_counts_and_no_problems(desk):
    config, data = desk
    text, ok = report(config)
    assert ok
    tasks = len(yaml.safe_load((data / "tasks.yaml").read_text(encoding="utf-8")))
    assert f"tasks.yaml: {tasks} entries" in text
    assert f"{tasks} editable by proposals, 0 not" in text
    assert "policy: configured" in text and "ceiling propose" in text
    assert "no-agent-receipts" in text and "payments.yaml" in text
    assert "payments.yaml:" in text and "confirmed" in text


def test_the_report_never_contains_record_contents(desk):
    config, _ = desk
    text, _ = report(config)
    for bit in PRIVATE_BITS:
        assert bit not in text


def test_the_doctor_changes_nothing_and_creates_nothing(desk):
    config, data = desk
    before = tree_hash(data)
    report(config)
    assert tree_hash(data) == before and not config.proposals_dir.exists()


def test_the_report_names_the_preset_a_config_extends_by_file_name_only(desk):
    config, _ = desk
    text, _ = report(config)
    assert "preset: none" in text
    preset = Path("/somewhere/presets/business-kb-desk.yaml")
    text, ok = report(config.model_copy(update={"extends": preset}))
    assert ok and "preset: business-kb-desk.yaml" in text and "somewhere" not in text


def test_no_policy_is_reported_as_the_read_only_default(desk):
    config, _ = desk
    text, ok = report(config.model_copy(update={"policy": None}))
    assert ok and "not configured: read-only default" in text
    assert "propose tools allowed: no" in text


def test_tasks_the_editor_cannot_handle_are_counted_and_named_by_id(desk):
    config, data = desk
    path = data / "tasks.yaml"
    text = path.read_text(encoding="utf-8")
    first = text.splitlines()[0]
    path.write_text(text.replace(first, first + "  # keep", 1), encoding="utf-8", newline="")
    out, ok = report(config)
    assert "1 not editable" in out and "brightside-bakery-1" in out
    assert ok  # worth knowing, not a configuration error


def test_the_task_layout_is_summarised_by_shape_and_field_names_only(desk):
    config, data = desk
    (data / "tasks.yaml").write_text(
        "# a comment line\n"
        "- {id: a-1, client_ref: x, title: SECRETTITLE, status: open}\n"
        "- {id: a-2, client_ref: x, title: t, status: open}  # trailing\n"
        "- id: a-3\n"
        "  client_ref: x\n"
        "  title: SECRETBLOCK\n"
        "  status: open\n"
        "\n"
        "- id: a-4\n"
        "  # inner comment\n"
        "  client_ref: x\n"
        "  title: t\n"
        "  status: done\n"
        "  done: 2026-01-01\n",
        encoding="utf-8",
    )
    out, _ = report(config)
    assert "layout: 4 entries: 2 block-style, 1 one-line flow, 1 one-line flow with trailing" in out
    assert "comment lines: 2" in out and "blank lines: 1" in out
    assert "fields seen: client_ref, done, id, status, title" in out
    assert "SECRETTITLE" not in out and "SECRETBLOCK" not in out


def test_text_inside_multi_line_notes_is_never_listed_as_a_field(desk):
    config, data = desk
    (data / "tasks.yaml").write_text(
        "- id: a-1\n"
        "  client_ref: x\n"
        "  title: t\n"
        "  status: open\n"
        "  notes: |\n"
        "    Steps: SECRETSTEP\n"
        "    PLAN: SECRETPLAN\n"
        "    https://example.test/SECRETURL\n"
        "  zzsecretfield: 1\n",
        encoding="utf-8",
    )
    out, _ = report(config)
    for leak in (
        "Steps",
        "SECRETSTEP",
        "PLAN",
        "SECRETPLAN",
        "SECRETURL",
        "https",
        "zzsecretfield",
    ):
        assert leak not in out
    assert "fields seen: client_ref, id, notes, status, title" in out
    assert "1 other field name(s) not shown" in out


def test_a_proposals_folder_inside_the_data_folder_is_a_problem(desk):
    config, data = desk
    out, ok = report(config.model_copy(update={"proposals_dir": data / "proposals"}))
    assert not ok and "inside the data folder" in out


def test_a_policy_naming_an_unknown_tool_is_a_problem(desk):
    config, _ = desk
    bad = Policy.read_only("main", ["list_clients", "lst_clients"])
    out, ok = report(config.model_copy(update={"policy": bad}))
    assert not ok and "lst_clients" in out


def test_a_rule_guarding_a_file_that_does_not_exist_is_a_problem(desk):
    config, data = desk
    (data / "hours.yaml").unlink()
    out, ok = report(config)
    assert not ok and "hours.yaml" in out and "MISSING" in out


def test_data_that_does_not_load_is_reported_by_file_and_entry_not_value(desk):
    config, data = desk
    (data / "payments.yaml").write_text(
        "- {client_ref: brightside-bakery, date: 2026-06-03, confirmed: true, note: SECRETNOTE}\n",
        encoding="utf-8",
    )
    out, ok = report(config)
    assert not ok and "payments.yaml entry 1" in out and "SECRETNOTE" not in out


def test_existing_proposals_are_counted_with_their_statuses(desk):
    config, _ = desk
    from opsdesk.proposals import ProposalService, ProposalStore

    svc = ProposalService(
        config.data_dir,
        ProposalStore(config.proposals_dir),
        config.policy,
        editable={"tasks.yaml"},
    )
    tasks = (config.data_dir / "tasks.yaml").read_text(encoding="utf-8")
    extra = "- {id: x-1, client_ref: acme-internal, title: n, status: open}\n"
    svc.propose("t", "tasks.yaml", tasks + extra, "r")
    out, _ = report(config)
    assert "proposals filed: 1 (1 pending)" in out


def test_cli_prints_the_report_and_sets_the_exit_code(desk, tmp_path, capsys):
    config, data = desk
    cfg = tmp_path / "ops-desk.config.yaml"
    cfg.write_text(
        "data_dir: data\nproposals_dir: proposals\nself_entity: {slug: acme-internal,"
        " profile: acme-internal.md}\n",
        encoding="utf-8",
    )
    assert cli.main(["doctor", "--config", str(cfg)]) == 0
    assert "tasks.yaml" in capsys.readouterr().out
    (data / "payments.yaml").write_text("not: a list\n", encoding="utf-8")
    assert cli.main(["doctor", "--config", str(cfg)]) == 1
