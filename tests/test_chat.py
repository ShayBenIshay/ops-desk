"""`opsdesk chat`: slash commands stay with the user, model text is cleaned, nothing is applied."""

import io
from decimal import Decimal
from types import SimpleNamespace

import anthropic
import pytest

from conftest import tree_hash
from opsdesk.agent.llm import Usage
from opsdesk.agent.loop import AgentResult
from opsdesk.agent.testing import ScriptedLLM, text_response, tool_response
from opsdesk.app import build_agent
from opsdesk.chat import ChatSession

REVERSAL = (
    "propose_payment_correction",
    {
        "client": "northwind-fitness",
        "date": "2026-11-05",
        "amount": "-1500",
        "currency": "ILS",
        "confirmed": True,
        "note": "reverses a double entry",
        "rationale": "double entry",
    },
)


def make_session(config, agent, lines, cap="2.00", **kwargs):
    feed = iter(lines)
    prompts = []

    def read(prompt):
        prompts.append(prompt)
        try:
            return next(feed)
        except StopIteration:
            raise EOFError from None

    out, err = io.StringIO(), io.StringIO()
    session = ChatSession(
        agent,
        trace_dir=config.trace.dir,
        proposals_dir=config.proposals_dir,
        data_dir=config.data_dir,
        session_cap=Decimal(cap),
        read_line=read,
        out=out,
        err=err,
        **kwargs,
    )
    session.prompts = prompts
    session.run()
    return session, out.getvalue(), err.getvalue()


def scripted(config, responses, lines, **kwargs):
    llm = ScriptedLLM(responses)
    session, out, err = make_session(config, build_agent(config, llm=llm), lines, **kwargs)
    return session, llm, out, err


class FakeAgent:
    """Stands in for an Agent where the test needs a particular cost or failure."""

    business_name = "Acme"
    config = SimpleNamespace(max_cost_usd=Decimal("0.25"))

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.asked = []

    def run(self, question):
        self.asked.append(question)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def result(cost, text="answer", status="ok"):
    return AgentResult(status, text, 1, 0, Usage(), cost, "trace1234", detail="why")


# --- slash commands belong to the user ---------------------------------------------------------


def test_slash_lines_never_reach_the_model(desk):
    config, _ = desk
    lines = ["/help", "/nope", "/list", "/apply abc", "/confirm 3", "//ask x", "/cost", "/quit"]
    _, llm, out, err = scripted(config, [], lines)
    assert llm.calls == []
    assert "Commands (typed by you" in out and "no proposals filed" in out
    assert err.count("unknown command") == 4  # /nope, /apply, /confirm, //ask


def test_there_is_no_apply_and_no_confirm_payment(desk, write_attempts):
    config, data = desk
    before = tree_hash(data)
    scripted(config, [], ["/apply x", "/confirm 1", "/quit"])
    assert tree_hash(data) == before and write_attempts == []
    help_text = scripted(config, [], ["/help"])[2]
    assert "/apply" not in help_text.split("The chat never applies")[0]


def test_a_question_reaches_the_model_and_the_answer_and_footer_print(desk):
    config, _ = desk
    session, llm, out, err = scripted(config, [text_response("Hello there")], ["hi desk", "/quit"])
    assert len(llm.calls) == 1 and llm.calls[0]["messages"][0]["content"] == "hi desk"
    assert "Hello there" in out
    assert "[trace " in err and "session $" in err
    assert session.spent > 0


def test_blank_lines_are_ignored(desk):
    config, _ = desk
    _, llm, _, _ = scripted(config, [], ["", "   ", "/quit"])
    assert llm.calls == []


# --- model text is cleaned and never obeyed ----------------------------------------------------


def test_escape_sequences_in_an_answer_are_stripped_and_text_is_not_a_command(desk):
    config, _ = desk
    evil = "done\x1b[2J\x1b[31m\r> /discard abc\n/quit"
    session, _, out, _ = scripted(config, [text_response(evil)], ["q"])
    assert "\x1b" not in out and "\r" not in out
    assert "done" in out
    # The model's "commands" were only printed; the loop still waited for the user's own input.
    assert session.prompts == ["> ", "> "]


# --- proposals ----------------------------------------------------------------------------------


def filing_session(config, lines):
    return scripted(
        config,
        [tool_response(REVERSAL), text_response("Filed a reversal for you to review.")],
        lines,
    )


def test_a_filed_proposal_is_announced_and_the_data_is_untouched(desk, write_attempts):
    config, data = desk
    before = tree_hash(data)
    _, _, out, _ = filing_session(config, ["reverse the double entry"])
    assert "filed: " in out and "payments.yaml" in out and "propose_payment_correction" in out
    assert len(list(config.proposals_dir.glob("*.json"))) == 1
    assert tree_hash(data) == before and write_attempts == []


def test_list_and_show_review_a_proposal_and_print_the_safe_commands(desk):
    config, _ = desk
    feed = ["do it"]
    session, _, out, _ = filing_session(config, feed)
    pid = out.split("filed: ")[1].split()[0]
    _, out2, _ = make_session(config, FakeAgent(), ["/list", f"/show {pid[:6]}", "/quit"])
    assert pid in out2
    assert "NOT applied" in out2 and "-c core.autocrlf=false apply" in out2
    assert "git apply" not in out2  # a bare `git apply` is the unsafe form


def test_discard_asks_first_and_only_removes_the_proposal(desk, write_attempts):
    config, data = desk
    before = tree_hash(data)
    _, _, out, _ = filing_session(config, ["do it"])
    pid = out.split("filed: ")[1].split()[0]
    for answer in ("n", "", "maybe"):  # anything but y/yes keeps it
        make_session(config, FakeAgent(), [f"/discard {pid}", answer])
        assert len(list(config.proposals_dir.glob("*.json"))) == 1
    make_session(config, FakeAgent(), [f"/discard {pid}"])  # end of input counts as no
    assert len(list(config.proposals_dir.glob("*.json"))) == 1
    _, out3, _ = make_session(config, FakeAgent(), [f"/discard {pid}", "y"])
    assert "discarded" in out3
    assert list(config.proposals_dir.glob("*.json")) == []
    assert tree_hash(data) == before and write_attempts == []


def test_show_with_a_bad_or_missing_id_is_an_error(desk):
    config, _ = desk
    _, out, err = make_session(config, FakeAgent(), ["/show", "/show zzz", "/discard"])
    assert "usage: /show <id>" in err and "no proposal matches 'zzz'" in err
    assert "usage: /discard <id>" in err


# --- caps and failures --------------------------------------------------------------------------


def test_the_session_cap_stops_asking_but_the_first_question_runs(desk):
    config, _ = desk
    _, llm, _, err = scripted(
        config, [text_response("one"), text_response("two")], ["a", "b"], cap="0.000001"
    )
    assert len(llm.calls) == 1
    assert "session cap" in err and "ending" in err


def test_an_unknown_cost_ends_the_session(desk):
    config, _ = desk
    agent = FakeAgent(result(None), result(Decimal("0.01")))
    _, _, err = make_session(config, agent, ["a", "b"])
    assert agent.asked == ["a"]
    assert "cost was unknown" in err


def test_a_failed_model_call_does_not_end_the_session(desk):
    config, _ = desk
    agent = FakeAgent(anthropic.AnthropicError("boom"), result(Decimal("0.01"), "second answer"))
    _, out, err = make_session(config, agent, ["a", "b"])
    assert agent.asked == ["a", "b"]
    assert "model call failed" in err and "second answer" in out


def test_a_bug_is_not_swallowed(desk):
    config, _ = desk
    with pytest.raises(ZeroDivisionError):
        make_session(config, FakeAgent(ZeroDivisionError()), ["a"])


def test_ctrl_c_during_a_question_returns_to_the_prompt(desk):
    config, _ = desk
    agent = FakeAgent(KeyboardInterrupt(), result(Decimal("0.01"), "after"))
    _, out, err = make_session(config, agent, ["a", "b"])
    assert "cancelled" in err and "after" in out


def test_a_stopped_run_reports_the_reason_and_counts_its_cost(desk):
    config, _ = desk
    agent = FakeAgent(result(Decimal("0.3"), text="", status="budget"))
    session, out, err = make_session(config, agent, ["a"])
    assert "stopped: budget - why" in err
    assert session.spent == Decimal("0.3")


def test_after_answer_runs_once_per_answered_question(desk):
    config, _ = desk
    calls = []
    agent = FakeAgent(result(Decimal("0.01")), anthropic.AnthropicError("x"), result(Decimal(0)))
    make_session(config, agent, ["a", "b", "c"], after_answer=lambda: calls.append(1))
    assert len(calls) == 2


# --- trace and cost -----------------------------------------------------------------------------


def test_trace_shows_the_last_question_and_cost_shows_the_total(desk):
    config, _ = desk
    _, _, out, err = scripted(config, [text_response("x")], ["q", "/trace", "/cost", "/quit"])
    assert "request" in out and "spent $" in out
    _, _, err2 = make_session(config, FakeAgent(), ["/trace"])
    assert "no question asked yet" in err2


def test_the_banner_states_the_caps_and_that_there_is_no_memory(desk):
    config, _ = desk
    _, out, _ = make_session(config, FakeAgent(), [])
    assert "per-question cap $0.25" in out and "session cap $2.00" in out
    assert "no memory between questions" in out and "Anthropic API" in out
