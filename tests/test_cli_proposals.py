import pytest

from opsdesk import cli
from opsdesk.policy import Policy
from opsdesk.proposals import ProposalService, ProposalStore

TASKS = "- {id: t-1, client_ref: a, title: one, status: open}\n"


@pytest.fixture()
def filed(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "tasks.yaml").write_text(TASKS, encoding="utf-8")
    store = ProposalStore(tmp_path / "proposals")
    service = ProposalService(
        data, store, Policy.read_only("main", ["x"]), editable={"tasks.yaml"}, exclusive=False
    )
    first = service.propose("propose_task_update", "tasks.yaml", TASKS.replace("one", "uno"), "fix")
    second = service.propose(
        "propose_task_update", "tasks.yaml", TASKS.replace("open", "done"), "x"
    )
    return store, first, second


def test_list_shows_each_proposal(filed, capsys):
    store, first, second = filed
    assert cli.main(["proposals", "list", "--dir", str(store.dir)]) == 0
    out = capsys.readouterr().out
    assert first.id in out and second.id in out and "tasks.yaml" in out


def test_list_with_nothing_filed_says_so(tmp_path, capsys):
    assert cli.main(["proposals", "list", "--dir", str(tmp_path / "none")]) == 0
    assert "no proposals" in capsys.readouterr().out


def test_show_prints_the_rationale_the_diff_and_how_to_apply_it(filed, capsys):
    store, first, _ = filed
    assert cli.main(["proposals", "show", "--dir", str(store.dir), first.id]) == 0
    out = capsys.readouterr().out
    assert "fix" in out and "+- {id: t-1" in out and "NOT applied" in out
    assert f"{first.id}.patch" in out
    # The printed command must not let git rewrite the file's line endings (core.autocrlf).
    assert "-c core.autocrlf=false apply" in out
    assert "git apply" not in out  # a bare `git apply` is the unsafe form
    assert "--check" in out and "-R" in out  # the dry run and the undo are spelled out


def test_show_prints_a_ready_to_run_command_when_the_data_folder_is_known(filed, capsys):
    store, first, _ = filed
    data = store.dir.parent / "data"
    cli.main(["proposals", "show", "--dir", str(store.dir), "--data-dir", str(data), first.id])
    out = capsys.readouterr().out
    assert f'git -C "{data}" -c core.autocrlf=false apply' in out
    assert f'"{store.dir / (first.id + ".patch")}"' in out


def test_show_accepts_a_unique_prefix(filed, capsys):
    store, first, second = filed
    prefix = next(n for n in range(1, 13) if first.id[:n] != second.id[:n])
    assert cli.main(["proposals", "show", "--dir", str(store.dir), first.id[:prefix]]) == 0
    assert first.id in capsys.readouterr().out


def test_show_with_an_unknown_or_ambiguous_id_fails(filed, capsys):
    store, first, second = filed
    assert cli.main(["proposals", "show", "--dir", str(store.dir), "zzzz"]) == 1
    assert "no proposal" in capsys.readouterr().err
    common = ""
    for a, b in zip(first.id, second.id, strict=False):
        if a != b:
            break
        common += a
    if common:  # ids that happen to share a prefix: that prefix is ambiguous
        assert cli.main(["proposals", "show", "--dir", str(store.dir), common]) == 1
        assert "ambiguous" in capsys.readouterr().err


def test_list_and_show_report_status_when_the_data_folder_is_known(filed, capsys):
    store, first, second = filed
    data = str(store.dir.parent / "data")
    cli.main(["proposals", "list", "--dir", str(store.dir), "--data-dir", data])
    out = capsys.readouterr().out
    assert out.count("pending, conflicts with") == 2  # both edit tasks.yaml from the same base
    cli.main(["proposals", "show", "--dir", str(store.dir), "--data-dir", data, first.id])
    assert f"status:    pending, conflicts with {second.id}" in capsys.readouterr().out


def test_status_is_unknown_without_a_data_folder(filed, capsys):
    store, first, _ = filed
    cli.main(["proposals", "show", "--dir", str(store.dir), first.id])
    assert "status:    unknown" in capsys.readouterr().out


def test_status_turns_applied_and_stale_as_the_data_changes(filed, capsys):
    store, first, second = filed
    data = store.dir.parent / "data"
    (data / "tasks.yaml").write_text(TASKS.replace("one", "uno"), encoding="utf-8", newline="")
    cli.main(["proposals", "list", "--dir", str(store.dir), "--data-dir", str(data)])
    lines = {ln.split()[0]: ln for ln in capsys.readouterr().out.splitlines()}
    assert "applied" in lines[first.id] and "stale" in lines[second.id]


def test_the_config_flag_also_supplies_the_data_folder(filed, capsys):
    store, first, _ = filed
    config = store.dir.parent / "ops-desk.config.yaml"
    config.write_text("data_dir: data\nself_entity: {slug: me, profile: me.md}\n", encoding="utf-8")
    cli.main(["proposals", "show", "--config", str(config), first.id])
    assert "status:    pending" in capsys.readouterr().out


def test_discard_removes_a_proposal_and_says_the_data_was_not_touched(filed, capsys):
    store, first, second = filed
    assert cli.main(["proposals", "discard", "--dir", str(store.dir), first.id]) == 0
    assert "not touched" in capsys.readouterr().out
    assert [p.id for p in store.list()] == [second.id]
    assert (store.dir.parent / "data" / "tasks.yaml").read_text(encoding="utf-8") == TASKS


def test_discard_accepts_a_unique_prefix_and_rejects_unknown_ids(filed, capsys):
    store, first, second = filed
    assert cli.main(["proposals", "discard", "--dir", str(store.dir), "zzzz"]) == 1
    assert "no proposal" in capsys.readouterr().err
    prefix = next(n for n in range(1, 13) if first.id[:n] != second.id[:n])
    assert cli.main(["proposals", "discard", "--dir", str(store.dir), first.id[:prefix]]) == 0
    assert len(store.list()) == 1


def test_there_is_no_apply_command(filed):
    store, first, _ = filed
    with pytest.raises(SystemExit):
        cli.main(["proposals", "apply", "--dir", str(store.dir), first.id])


def test_the_config_flag_finds_the_proposals_folder(filed, capsys):
    store, first, _ = filed
    config = store.dir.parent / "ops-desk.config.yaml"  # proposals_dir defaults to ./proposals
    config.write_text("data_dir: data\nself_entity: {slug: me, profile: me.md}\n", encoding="utf-8")
    assert cli.main(["proposals", "list", "--config", str(config)]) == 0
    assert first.id in capsys.readouterr().out
