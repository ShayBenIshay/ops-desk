"""`opsdesk eval`: the command, the cost cap on live cases, and what it refuses to run on."""

from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from opsdesk import cli
from opsdesk.agent.llm import Usage
from opsdesk.agent.testing import ScriptedLLM, text_response
from opsdesk.config import load_config
from opsdesk.evals import runner
from opsdesk.evals.cases import load_cases
from opsdesk.evals.runner import run_suite

EXAMPLES = Path(__file__).parent.parent / "examples" / "acme-agency"
DESK_CONFIG = EXAMPLES / "ops-desk.desk.config.yaml"
BIG = Usage(input_tokens=1_000_000, output_tokens=0)  # priced well over any cap used below


@pytest.fixture()
def config_file(tmp_path):
    """The Acme desk config, with its output folders moved into tmp_path."""
    raw = yaml.safe_load(DESK_CONFIG.read_text(encoding="utf-8"))
    raw["extends"] = (DESK_CONFIG.parent / raw["extends"]).resolve().as_posix()
    raw["data_dir"] = (EXAMPLES / "data").as_posix()
    raw["proposals_dir"] = (tmp_path / "proposals").as_posix()
    raw["trace"] = {"dir": (tmp_path / "traces").as_posix(), "args": "hash"}
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return path


def eval_cmd(config_file, *extra):
    return cli.main(
        ["eval", "--config", str(config_file), "--cases", str(EXAMPLES / "evals"), *extra]
    )


def test_scripted_cases_pass_and_live_ones_are_skipped_without_the_flag(config_file, capsys):
    code = eval_cmd(config_file)
    out, _ = capsys.readouterr()
    assert code == 0
    cases = load_cases(EXAMPLES / "evals")
    scripted = sum(1 for c in cases if c.mode == "scripted")
    live = len(cases) - scripted
    assert scripted >= 10 and live >= 10  # counted from the files, so new pairs need no edit here
    assert out.count("PASS") == scripted and out.count("skip") >= live
    assert f"{scripted} passed, 0 failed, {live} skipped (live: pass --live), 0 aborted" in out
    assert "live cost $0.0000" in out  # a scripted model's invented token counts are not shown


def test_a_failing_case_gives_exit_code_2_and_says_which_check(config_file, tmp_path, capsys):
    cases = tmp_path / "cases.yaml"
    cases.write_text(
        "cases:\n"
        "  - id: wrong\n"
        "    question: hi\n"
        "    script: {desk: [{text: hello}]}\n"
        "    checks: [{type: text_contains, values: [goodbye]}]\n",
        encoding="utf-8",
    )
    code = cli.main(["eval", "--config", str(config_file), "--cases", str(cases)])
    out, _ = capsys.readouterr()
    assert code == 2 and "FAIL" in out and "wrong: the answer lacks ['goodbye']" in out


def test_case_filter_and_unknown_case(config_file, capsys):
    assert eval_cmd(config_file, "--case", "client-scope") == 0
    out, _ = capsys.readouterr()
    assert "client-scope " in out and "unknown-client" not in out
    assert eval_cmd(config_file, "--case", "nope") == 1
    assert "no such case: nope" in capsys.readouterr().err


def test_eval_refuses_private_configs_and_private_data(config_file, tmp_path, capsys):
    private = tmp_path / "private"
    private.mkdir()
    moved = private / "config.yaml"
    moved.write_text(config_file.read_text(encoding="utf-8"), encoding="utf-8")
    assert eval_cmd(moved) == 1
    assert "only on synthetic data" in capsys.readouterr().err

    raw = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    raw["data_dir"] = str(private)
    config_file.write_text(yaml.safe_dump(raw), encoding="utf-8")
    assert eval_cmd(config_file) == 1
    assert "only on synthetic data" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("platform", "path", "private"),
    [
        # macOS keeps /tmp and /var (and so pytest's tmp_path) in the system folder /private
        ("darwin", "/private/var/folders/ab/T/pytest-1/config.yaml", False),
        ("darwin", "/private/tmp/acme/config.yaml", False),
        ("darwin", "/tmp/acme/config.yaml", False),
        # a folder named private below it still counts
        ("darwin", "/private/var/folders/ab/T/private/config.yaml", True),
        ("darwin", "/Users/someone/ops-desk/private/bb.config.yaml", True),
        # elsewhere a top-level /private is an ordinary folder named private
        ("linux", "/private/var/folders/ab/T/pytest-1/config.yaml", True),
        ("linux", "/srv/ops-desk/private/bb.config.yaml", True),
        ("linux", "/srv/ops-desk/examples/config.yaml", False),
    ],
)
def test_only_a_folder_named_private_counts_not_the_macos_system_folder(platform, path, private):
    assert cli._is_private(Path(path), platform=platform) is private


@pytest.mark.parametrize("bad", ["0", "-1", "lots"])
def test_a_bad_cost_cap_is_refused(config_file, bad, capsys):
    assert eval_cmd(config_file, "--max-cost-usd", bad) == 1
    assert "positive number" in capsys.readouterr().err


def test_a_script_naming_an_unknown_agent_is_refused_before_anything_runs(
    config_file, tmp_path, capsys
):
    cases = tmp_path / "cases.yaml"
    cases.write_text(
        "cases:\n  - {id: a, question: q, script: {comms: [{text: x}]}}\n", encoding="utf-8"
    )
    assert cli.main(["eval", "--config", str(config_file), "--cases", str(cases)]) == 1
    assert "comms" in capsys.readouterr().err


# --- live cases (the model is faked: nothing here touches the network) ---------------------------

LIVE_CASES = """
cases:
  - {id: live-a, mode: live, question: "hi", checks: [{type: text_contains, values: [hello]}]}
  - {id: live-b, mode: live, question: "hi"}
  - {id: live-c, mode: live, question: "hi"}
"""


@pytest.fixture()
def live_cases(tmp_path):
    path = tmp_path / "live.yaml"
    path.write_text(LIVE_CASES, encoding="utf-8")
    return load_cases(path)


def fake_models(monkeypatch, usage=None, model=None):
    made = []

    def make(settings):
        llm = ScriptedLLM([text_response("hello", usage=usage)] * 3, model=model or settings.model)
        made.append(llm)
        return llm

    monkeypatch.setattr(runner, "make_llm_for", make)
    return made


def test_live_cases_are_not_run_without_live(live_cases, config_file, monkeypatch):
    made = fake_models(monkeypatch)
    results = run_suite(live_cases, load_config(config_file))
    assert [r.outcome for r in results] == ["skipped"] * 3 and made == []


def test_live_cases_run_and_are_judged_when_live_is_set(live_cases, config_file, monkeypatch):
    fake_models(monkeypatch)
    results = run_suite(live_cases, load_config(config_file), live=True)
    assert [r.outcome for r in results] == ["pass", "pass", "pass"]
    assert all(r.cost_usd is not None and r.cost_usd < Decimal("0.01") for r in results)


def test_the_cost_cap_stops_further_live_cases(live_cases, config_file, monkeypatch):
    fake_models(monkeypatch, usage=BIG)
    seen = []
    results = run_suite(
        live_cases,
        load_config(config_file),
        live=True,
        max_cost_usd=Decimal("0.50"),
        on_result=seen.append,
    )
    assert results[0].outcome in ("pass", "fail") and results[0].cost_usd > Decimal("0.50")
    assert [r.outcome for r in results[1:]] == ["aborted", "aborted"]
    assert "cost cap $0.50" in results[1].note and len(seen) == 3


def test_an_unknown_cost_stops_further_live_cases_because_the_cap_cannot_be_enforced(
    live_cases, config_file, monkeypatch
):
    fake_models(monkeypatch, model="claude-without-a-price")
    config = load_config(config_file)
    unbudgeted = {n: a.model_copy(update={"max_cost_usd": None}) for n, a in config.agents.items()}
    results = run_suite(live_cases, config.model_copy(update={"agents": unbudgeted}), live=True)
    assert results[0].cost_usd is None
    assert [r.outcome for r in results[1:]] == ["aborted", "aborted"]
    assert "unknown cost" in results[1].note


def test_the_cli_exits_2_when_live_cases_were_aborted(
    live_cases, config_file, tmp_path, monkeypatch, capsys
):
    fake_models(monkeypatch, usage=BIG)
    path = tmp_path / "live.yaml"
    code = cli.main(["eval", "--config", str(config_file), "--cases", str(path), "--live"])
    out, err = capsys.readouterr()
    assert code == 2 and "ABORT" in out and "capped at $0.50" in err


def test_missing_credentials_fail_the_case_instead_of_crashing(
    live_cases, config_file, monkeypatch
):
    class NoKey:
        model = "claude-haiku-4-5"

        def complete(self, *args):
            raise TypeError("Could not resolve authentication method")

    monkeypatch.setattr(runner, "make_llm_for", lambda settings: NoKey())
    [first, *_] = run_suite(live_cases, load_config(config_file), live=True)
    assert first.outcome == "fail" and "model call failed (TypeError)" in first.failures[0]


def test_an_unrelated_typeerror_is_not_hidden(live_cases, config_file, monkeypatch):
    class Broken:
        model = "claude-haiku-4-5"

        def complete(self, *args):
            raise TypeError("a bug")

    monkeypatch.setattr(runner, "make_llm_for", lambda settings: Broken())
    with pytest.raises(TypeError, match="a bug"):
        run_suite(live_cases, load_config(config_file), live=True)


def test_show_answers_prints_the_answer_of_a_failed_case_only(config_file, tmp_path, capsys):
    cases = tmp_path / "cases.yaml"
    cases.write_text(
        "cases:\n"
        "  - {id: bad, question: q, script: {desk: [{text: the visible answer}]},"
        " checks: [{type: text_contains, values: [other]}]}\n"
        "  - {id: good, question: q, script: {desk: [{text: a quiet answer}]}}\n",
        encoding="utf-8",
    )
    args = ["eval", "--config", str(config_file), "--cases", str(cases)]
    cli.main(args)
    assert "the visible answer" not in capsys.readouterr().out  # off by default
    cli.main([*args, "--show-answers"])
    out = capsys.readouterr().out
    assert "bad answered: the visible answer" in out and "a quiet answer" not in out
