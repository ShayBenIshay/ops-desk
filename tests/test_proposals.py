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


def service(dirs, rules=None, files=("tasks.yaml", "hours.yaml"), exclusive=True):
    data, proposals = dirs
    policy = Policy.model_validate(
        {
            "agents": {"main": {"max_risk": "propose", "tools": ["x"]}},
            "rules": rules or {"append-only": {"files": ["hours.yaml"]}},
        }
    )
    return ProposalService(
        data, ProposalStore(proposals), policy, editable=set(files), exclusive=exclusive
    )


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
    svc = service(dirs, exclusive=False)
    a = svc.propose("t", "tasks.yaml", TASKS + "- {id: t-3, client_ref: a, title: x}\n", "a")
    b = svc.propose("t", "tasks.yaml", TASKS + "- {id: t-4, client_ref: a, title: y}\n", "b")
    other = svc.propose("t", "hours.yaml", HOURS + HOURS, "c")
    status = proposal_statuses([a, b, other], dirs[0])
    assert status[a.id] == f"pending, conflicts with {b.id}"
    assert status[b.id] == f"pending, conflicts with {a.id}"
    assert status[other.id] == "pending"  # a different file never conflicts


def test_applying_one_conflicting_proposal_makes_the_other_stale(dirs):
    svc = service(dirs, exclusive=False)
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


# --- the diff reports only what changed, even in big files full of repeated lines ----------------


def test_a_diff_never_reports_an_unchanged_line_as_changed_in_a_large_repetitive_file(dirs):
    # A ledger-like file: 150 entries whose `date`, `amount` and `confirmed` lines repeat in every
    # entry. Changing `date` and `confirmed` of one entry leaves `amount` unchanged between them,
    # with no unique line in between to anchor on.
    block = (
        "- client: c-{n}\n  date: 2026-01-01\n  amount: 1500\n  confirmed: false\n  note: same\n"
    )
    text = "".join(block.format(n=n) for n in range(150))
    write_data(dirs, "tasks.yaml", text)
    target = block.format(n=7)
    new = text.replace(
        target,
        target.replace("date: 2026-01-01", "date: 2026-11-05").replace(
            "confirmed: false", "confirmed: true"
        ),
    )
    p = service(dirs).propose("t", "tasks.yaml", new, "r")
    removed = [ln for ln in p.diff.splitlines() if ln.startswith("-") and not ln.startswith("---")]
    added = [ln for ln in p.diff.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
    assert removed == ["-  date: 2026-01-01", "-  confirmed: false"]
    assert added == ["+  date: 2026-11-05", "+  confirmed: true"]


def test_a_large_diff_is_still_a_valid_patch_that_applies(dirs):
    block = "- id: e-{n}\n  amount: 1\n  currency: ILS\n  confirmed: false\n  note: same\n"
    text = "".join(block.format(n=n) for n in range(150))
    write_data(dirs, "tasks.yaml", text)
    new = text.replace("  note: same\n", "  note: different\n", 2)
    p = service(dirs).propose("t", "tasks.yaml", new, "r")
    if shutil.which("git") is None:
        pytest.skip("git not available")
    patch = dirs[1] / f"{p.id}.patch"
    subprocess.run(
        ["git", "-c", "core.autocrlf=false", "apply", str(patch)],
        cwd=dirs[0],
        check=True,
        capture_output=True,
    )
    assert (dirs[0] / "tasks.yaml").read_text(encoding="utf-8") == new


# --- one pending proposal per file -------------------------------------------------------------


def test_a_second_pending_proposal_for_the_same_file_is_refused_and_names_the_blocker(dirs):
    svc = service(dirs)
    first = svc.propose("t", "tasks.yaml", TASKS.replace("one", "uno"), "a")
    with pytest.raises(ProposalError) as exc:
        svc.propose("t", "tasks.yaml", TASKS.replace("two", "dos"), "b")
    message = str(exc.value)
    assert first.id in message and "pending" in message
    assert "apply" in message and "discard" in message
    assert svc.store.list() == [first]  # nothing new was filed


def test_a_pending_proposal_on_another_file_does_not_block(dirs):
    svc = service(dirs)
    svc.propose("t", "tasks.yaml", TASKS.replace("one", "uno"), "a")
    assert svc.propose("t", "hours.yaml", HOURS + HOURS, "b").file == "hours.yaml"


def test_filing_the_identical_change_again_is_not_blocked_by_itself(dirs):
    svc = service(dirs)
    new = TASKS.replace("one", "uno")
    assert svc.propose("t", "tasks.yaml", new, "a") == svc.propose("t", "tasks.yaml", new, "b")


def test_once_the_first_is_applied_the_next_can_be_filed(dirs):
    svc = service(dirs)
    first = svc.propose("t", "tasks.yaml", TASKS.replace("one", "uno"), "a")
    write_data(dirs, "tasks.yaml", TASKS.replace("one", "uno"))  # the user applied it
    second = svc.propose("t", "tasks.yaml", TASKS.replace("one", "uno").replace("two", "dos"), "b")
    assert second.id != first.id


def test_a_stale_proposal_does_not_block(dirs):
    svc = service(dirs)
    svc.propose("t", "tasks.yaml", TASKS.replace("one", "uno"), "a")
    write_data(dirs, "tasks.yaml", TASKS.replace("two", "zwei"))  # changed some other way
    assert svc.propose("t", "tasks.yaml", TASKS.replace("two", "zwei") + "# x\n", "b")


def test_a_discarded_proposal_stops_blocking(dirs):
    svc = service(dirs)
    first = svc.propose("t", "tasks.yaml", TASKS.replace("one", "uno"), "a")
    assert svc.store.discard(first.id) is True
    assert svc.propose("t", "tasks.yaml", TASKS.replace("two", "dos"), "b")


def test_two_proposals_filed_at_the_same_moment_cannot_both_get_in(dirs):
    from concurrent.futures import ThreadPoolExecutor

    svc = service(dirs)

    def attempt(replacement):
        try:
            return svc.propose("t", "tasks.yaml", TASKS.replace(*replacement), "r")
        except ProposalError:
            return None

    for _ in range(5):
        for p in svc.store.list():
            svc.store.discard(p.id)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(attempt, [("one", "uno"), ("two", "dos")]))
        assert sorted(r is not None for r in results) == [False, True]
        assert len(svc.store.list()) == 1


def test_discard_removes_both_files_and_nothing_else(dirs):
    svc = service(dirs)
    p = svc.propose("t", "tasks.yaml", TASKS.replace("one", "uno"), "a")
    before = tree_hash(dirs[0])
    assert svc.store.discard(p.id) is True
    assert list(svc.store.dir.iterdir()) == [] and tree_hash(dirs[0]) == before


@pytest.mark.parametrize("bad", ["nope", "../data/tasks", "", "0123456789ab"])
def test_discard_refuses_unknown_or_path_like_ids(dirs, bad):
    svc = service(dirs)
    svc.propose("t", "tasks.yaml", TASKS.replace("one", "uno"), "a")
    assert svc.store.discard(bad) is False
    assert (dirs[0] / "tasks.yaml").read_text(encoding="utf-8") == TASKS


def test_store_lists_and_gets_proposals_newest_last(dirs):
    svc = service(dirs, exclusive=False)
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
