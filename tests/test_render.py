from decimal import Decimal

from opsdesk.agent.llm import Usage
from opsdesk.agent.loop import AgentResult
from opsdesk.render import clean_text, footer


def test_escape_sequences_and_control_characters_are_removed():
    dirty = "ok\x1b[2J\x1b[31mred\x07\x00 done\x7f\x9b"
    assert clean_text(dirty) == "ok[2J[31mred done"


def test_newlines_tabs_and_hebrew_survive():
    text = "שלום\tworld\nline two"
    assert clean_text(text) == text


def test_carriage_returns_cannot_overwrite_a_line():
    assert clean_text("real answer\rfake prompt> ") == "real answer\nfake prompt> "


def test_bidi_overrides_are_removed_but_plain_marks_stay():
    assert clean_text("a‮b⁦c") == "abc"
    assert clean_text("a‏b") == "a‏b"


def _result(cost):
    return AgentResult("ok", "x", 3, 4, Usage(), cost, "abc123")


def test_footer_shows_trace_turns_and_cost():
    assert footer(_result(Decimal("0.0412"))) == "[trace abc123 | 3 turns, 4 tool calls | $0.0412]"


def test_footer_with_session_total_and_unknown_cost():
    assert footer(_result(Decimal("0.1")), Decimal("0.25")).endswith("| session $0.2500]")
    assert "cost unknown" in footer(_result(None))
