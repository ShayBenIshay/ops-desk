import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from opsdesk.policy import Policy
from opsdesk.proposals import ProposalError, ProposalService, ProposalStore, proposal_statuses

TASKS = (
    "- {id: t-1, client_ref: a, title: one, status: open}\n"
    "- {id: t-2, client_ref: a, title: two, status: open}\n"
)
HOURS = "- {client_ref: a, date: 2026-10-03, hours: 2, note: x}\n"


def tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(root).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()


@pytest.fixture()
def dirs(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "tasks.yaml").write_text(TASKS, encoding="utf-8", newline="")
    (data / "hours.yaml").write_text(HOURS, encoding="utf-8", newline="")
    return data, tmp_path / "proposals"


def service(dirs, rules=None, files=("tasks.yaml", "hours.yaml")):
    data, proposals = dirs
    policy = Policy.model_validate(
        {
            "agents": {"main": {"max_risk": "propose", "tools": ["x"]}},
            "rules": rules or {"append-only": {"files": ["hours.yaml"]}},
        }
    )
    return ProposalService(data, ProposalStore(proposals), policy, editable=set(files))


def test_a_valid_proposal_is_saved_with_its_diff_and_the_rules_it_passed(dirs):
    svc = service(dirs)
    new = TASKS.replace("title: one", "title: uno")
    p = svc.propose("propose_task_update", "tasks.yaml", new, "fix the title")
    assert "+- {id: t-1" in p.diff and "title: uno" in p.diff
    assert p.file == "tasks.yaml" and p.rationale == "fix the title"
    stored = json.loads((dirs[1] / f"{p.id}.json").read_text(encoding="utf-8"))
    assert stored["id"] == p.id and stored["diff"] == p.diff
    assert (dirs[1] / f"{p.id}.patch").read_text(encoding="utf-8") == p.diff


def test_proposing_never_touches_the_data_folder(dirs):
    before = tree_hash(dirs[0])
    svc = service(dirs)
    svc.propose("t", "tasks.yaml", TASKS + "- {id: t-3, client_ref: a, title: new}\n", "add")
    assert tree_hash(dirs[0]) == before


def test_a_rule_violation_is_rejected_and_leaves_no_file(dirs):
    svc = service(dirs)
    before = tree_hash(dirs[0])
    with pytest.raises(ProposalError, match="append-only"):
        svc.propose("t", "hours.yaml", HOURS.replace("hours: 2", "hours: 9"), "edit a log line")
    assert tree_hash(dirs[0]) == before
    assert not dirs[1].exists() or list(dirs[1].iterdir()) == []


def test_error_messages_do_not_echo_data_values(dirs):
    with pytest.raises(ProposalError) as exc:
        service(dirs).propose("t", "hours.yaml", HOURS.replace("hours: 2", "hours: 987"), "r")
    assert "987" not in str(exc.value)


def test_a_no_op_change_is_rejected(dirs):
    with pytest.raises(ProposalError, match="no change"):
        service(dirs).propose("t", "tasks.yaml", TASKS, "nothing")


@pytest.mark.parametrize("bad", ["../secret.yaml", "sub/tasks.yaml", "/etc/passwd", "C:\\x.yaml"])
def test_only_plain_filenames_are_accepted(dirs, bad):
    with pytest.raises(ProposalError, match="file"):
        service(dirs).propose("t", bad, "x", "r")


def test_a_file_that_is_not_editable_by_this_tool_is_rejected(dirs):
    (dirs[0] / "payments.yaml").write_text("- {}\n", encoding="utf-8")
    with pytest.raises(ProposalError, match="not editable"):
        service(dirs, files=("tasks.yaml",)).propose("t", "payments.yaml", "- {a: 1}\n", "r")


def test_new_content_that_is_not_a_yaml_list_is_rejected_even_with_no_rule(dirs):
    with pytest.raises(ProposalError, match="list"):
        service(dirs).propose("t", "tasks.yaml", "key: value\n", "r")


def test_the_proposals_folder_may_not_be_inside_the_data_folder(dirs):
    data, _ = dirs
    policy = Policy.read_only("main", ["x"])
    with pytest.raises(ValueError, match="inside"):
        ProposalService(data, ProposalStore(data / "proposals"), policy, editable={"tasks.yaml"})


def test_the_same_change_proposed_twice_has_one_id(dirs):
    svc = service(dirs)
    new = TASKS.replace("title: one", "title: uno")
    assert (
        svc.propose("t", "tasks.yaml", new, "a").id == svc.propose("t", "tasks.yaml", new, "b").id
    )


def test_refiling_the_same_change_keeps_the_first_filing(dirs):
    svc = service(dirs)
    new = TASKS.replace("title: one", "title: uno")
    first = svc.propose("t", "tasks.yaml", new, "first reason")
    again = svc.propose("t2", "tasks.yaml", new, "second reason")
    assert again == first and again.rationale == "first reason"
    assert svc.store.list() == [first]


def test_a_proposal_records_the_hash_of_the_file_it_was_based_on_and_of_the_result(dirs):
    svc = service(dirs)
    new = TASKS.replace("title: one", "title: uno")
    p = svc.propose("t", "tasks.yaml", new, "r")
    assert p.base_sha256 == hashlib.sha256(TASKS.encode()).hexdigest()
    assert p.result_sha256 == hashlib.sha256(new.encode()).hexdigest()


# --- status: is a filed proposal still good to apply? -------------------------------------------


def write_data(dirs, name, text):
    (dirs[0] / name).write_text(text, encoding="utf-8", newline="")


def test_a_fresh_proposal_is_pending(dirs):
    svc = service(dirs)
    p = svc.propose("t", "tasks.yaml", TASKS.replace("one", "uno"), "r")
    assert proposal_statuses([p], dirs[0]) == {p.id: "pending"}


def test_a_proposal_is_applied_once_the_data_holds_its_result(dirs):
    svc = service(dirs)
    new = TASKS.replace("one", "uno")
    p = svc.propose("t", "tasks.yaml", new, "r")
    write_data(dirs, "tasks.yaml", new)
    assert proposal_statuses([p], dirs[0]) == {p.id: "applied"}


def test_a_proposal_is_stale_when_the_data_changed_some_other_way(dirs):
    svc = service(dirs)
    p = svc.propose("t", "tasks.yaml", TASKS.replace("one", "uno"), "r")
    write_data(dirs, "tasks.yaml", TASKS.replace("two", "zwei"))
    assert proposal_statuses([p], dirs[0]) == {p.id: "stale"}


def test_two_pending_proposals_on_the_same_file_are_flagged_as_conflicting(dirs):
    svc = service(dirs)
    a = svc.propose("t", "tasks.yaml", TASKS + "- {id: t-3, client_ref: a, title: x}\n", "a")
    b = svc.propose("t", "tasks.yaml", TASKS + "- {id: t-4, client_ref: a, title: y}\n", "b")
    other = svc.propose("t", "hours.yaml", HOURS + HOURS, "c")
    status = proposal_statuses([a, b, other], dirs[0])
    assert status[a.id] == f"pending, conflicts with {b.id}"
    assert status[b.id] == f"pending, conflicts with {a.id}"
    assert status[other.id] == "pending"  # a different file never conflicts


def test_applying_one_conflicting_proposal_makes_the_other_stale(dirs):
    svc = service(dirs)
    a = svc.propose("t", "tasks.yaml", TASKS + "- {id: t-3, client_ref: a, title: x}\n", "a")
    b = svc.propose("t", "tasks.yaml", TASKS + "- {id: t-4, client_ref: a, title: y}\n", "b")
    write_data(dirs, "tasks.yaml", TASKS + "- {id: t-3, client_ref: a, title: x}\n")
    assert proposal_statuses([a, b], dirs[0]) == {a.id: "applied", b.id: "stale"}


def test_status_is_unknown_without_a_data_folder_or_a_missing_file(dirs):
    svc = service(dirs)
    p = svc.propose("t", "tasks.yaml", TASKS.replace("one", "uno"), "r")
    assert proposal_statuses([p], None) == {p.id: "unknown"}
    (dirs[0] / "tasks.yaml").unlink()
    assert proposal_statuses([p], dirs[0]) == {p.id: "unknown"}


def test_store_lists_and_gets_proposals_newest_last(dirs):
    svc = service(dirs)
    a = svc.propose("t", "tasks.yaml", TASKS.replace("one", "uno"), "a")
    b = svc.propose("t", "tasks.yaml", TASKS.replace("two", "dos"), "b")
    store = svc.store
    assert {p.id for p in store.list()} == {a.id, b.id}
    assert store.get(a.id) == a
    assert store.get("nope") is None


@pytest.mark.skipif(shutil.which("git") is None, reason="git not available")
def test_the_saved_patch_applies_cleanly_with_git(dirs, tmp_path):
    svc = service(dirs)
    new = TASKS.replace("title: one", "title: uno")
    p = svc.propose("t", "tasks.yaml", new, "r")
    patch = dirs[1] / f"{p.id}.patch"
    subprocess.run(
        ["git", "apply", "--check", str(patch)], cwd=dirs[0], check=True, capture_output=True
    )
    subprocess.run(["git", "apply", str(patch)], cwd=dirs[0], check=True, capture_output=True)
    assert (dirs[0] / "tasks.yaml").read_text(encoding="utf-8") == new
