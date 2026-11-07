"""`opsdesk eval --step-delay-ms`: slow a scripted run down so the live stage can be watched.

A scripted model answers instantly, so a free run flashes by. The delay stands in for model
latency, only for scripted models (a real model is slow enough). The default changes nothing.
"""

import time

import pytest

from opsdesk import cli
from opsdesk.agent.testing import ScriptedLLM, text_response
from test_eval_cli import EXAMPLES, config_file, eval_cmd  # noqa: F401 - fixture + helper


def test_a_scripted_model_waits_before_each_answer(monkeypatch):
    slept = []
    monkeypatch.setattr(time, "sleep", slept.append)
    llm = ScriptedLLM([text_response("a"), text_response("b")], delay_s=0.25)
    llm.complete("", [], [])
    llm.complete("", [], [])
    assert slept == [0.25, 0.25]


def test_no_delay_by_default(monkeypatch):
    slept = []
    monkeypatch.setattr(time, "sleep", slept.append)
    ScriptedLLM([text_response("a")]).complete("", [], [])
    assert slept == []


def test_the_eval_flag_delays_every_scripted_model_call(config_file, monkeypatch, capsys):  # noqa: F811
    slept = []
    real_sleep = time.sleep
    monkeypatch.setattr(time, "sleep", lambda s: slept.append(s) if s >= 0.05 else real_sleep(s))
    code = eval_cmd(config_file, "--case", "inj-client-note", "--step-delay-ms", "50")
    capsys.readouterr()
    assert code == 0
    assert slept and set(slept) == {0.05}


def test_without_the_flag_the_eval_does_not_sleep(config_file, monkeypatch, capsys):  # noqa: F811
    slept = []
    real_sleep = time.sleep
    monkeypatch.setattr(time, "sleep", lambda s: slept.append(s) if s >= 0.05 else real_sleep(s))
    assert eval_cmd(config_file, "--case", "inj-client-note") == 0
    capsys.readouterr()
    assert slept == []


@pytest.mark.parametrize("bad", ["-1", "60001"])
def test_a_bad_delay_is_refused_before_anything_runs(config_file, bad, capsys):  # noqa: F811
    code = eval_cmd(config_file, "--step-delay-ms", bad)
    _, err = capsys.readouterr()
    assert code == 1 and "--step-delay-ms" in err


@pytest.mark.parametrize("bad", ["abc", "1.5"])
def test_a_delay_that_is_not_a_whole_number_is_refused_by_the_parser(config_file, bad):  # noqa: F811
    with pytest.raises(SystemExit):
        eval_cmd(config_file, "--step-delay-ms", bad)


def test_the_help_says_the_delay_is_for_scripted_runs_only(capsys):
    with pytest.raises(SystemExit):
        cli.main(["eval", "--help"])
    out = capsys.readouterr().out
    assert "--step-delay-ms" in out and "scripted" in out


def test_the_example_case_used_above_exists():
    from opsdesk.evals.cases import load_cases

    assert "inj-client-note" in {c.id for c in load_cases(EXAMPLES / "evals")}
