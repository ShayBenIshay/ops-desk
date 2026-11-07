"""The stage text channel's record type (`Say`), the short bubble text and the tool phrases.

What these tests guard: free text exists only in `Say` (never in `StageEvent`), it is cleaned and
capped, names stay identifiers, and a model-invented tool name never becomes a phrase of its own.
"""

import pytest
from pydantic import ValidationError

from opsdesk.config import StageConfig, load_config
from opsdesk.tracing.stage_events import StageEvent
from opsdesk.tracing.stage_text import MAX_TEXT, Say, shorten, tool_phrase
from test_alerts import SECRET
from test_web import write_config

BASE = {"trace": "t1", "span": "s1", "ts": "2026-11-06T10:00:00.000Z"}


def say(kind="ask", **kw):
    fields = {**BASE, "speaker": "you", "to": "desk", "text": "hello"}
    fields.update(kw)
    return Say.make(0, kind, **fields)


# --- the setting ---------------------------------------------------------------------------------


def test_the_text_switch_is_on_by_default(tmp_path):
    assert StageConfig().text is True
    assert load_config(write_config(tmp_path)).stage.text is True


def test_a_config_can_turn_the_text_off(tmp_path):
    cfg = load_config(write_config(tmp_path, "stage: {text: false}\n"))
    assert cfg.stage.text is False


def test_an_unknown_stage_setting_is_refused_naming_the_field(tmp_path):
    with pytest.raises(ValueError, match="txt"):
        load_config(write_config(tmp_path, "stage: {txt: true}\n"))


# --- the record ----------------------------------------------------------------------------------


def test_a_say_keeps_the_text_as_written_when_it_is_plain():
    s = say(text="What does Juniper Cafe owe for October? 1,500 ILS")
    assert s.text == "What does Juniper Cafe owe for October? 1,500 ILS"
    assert (s.kind, s.speaker, s.to) == ("ask", "you", "desk")


def test_terminal_control_characters_and_bidi_overrides_are_removed():
    s = say(text="ok\x1b[31m red\x07 bell\r\nnext‮ reversed⁦")
    assert "\x1b" not in s.text and "\x07" not in s.text and "\r" not in s.text
    assert "‮" not in s.text and "⁦" not in s.text
    assert s.text.splitlines()[1].startswith("next")  # newlines stay


def test_hebrew_text_survives():
    assert say(text="שלום, כמה חייבים לנו?").text == "שלום, כמה חייבים לנו?"


def test_text_is_capped_with_a_visible_marker():
    s = say(text="x" * 10_000)
    assert len(s.text) <= MAX_TEXT and s.text.endswith("[cut]")
    assert say(text="y" * MAX_TEXT).text == "y" * MAX_TEXT  # exactly at the cap is left alone


def test_names_that_are_not_identifiers_are_replaced():
    s = say(speaker=f"agent {SECRET}", to=SECRET)
    assert (s.speaker, s.to) == ("unknown", "unknown")


def test_you_is_a_valid_speaker_and_listener():
    s = say("answer", speaker="desk", to="you")
    assert (s.speaker, s.to) == ("desk", "you")


def test_a_non_string_text_becomes_empty_not_an_error():
    assert say(text=None).text == ""
    assert say(text=12345).text == ""


def test_an_unknown_kind_is_refused():
    with pytest.raises(ValueError):
        Say.make(0, "shout", **BASE, speaker="you", to="desk", text="x")


def test_extra_fields_are_refused_by_the_type():
    with pytest.raises(ValidationError):
        Say(v=1, i=0, kind="ask", speaker="you", to="desk", text="x", error="no", **BASE)


def test_the_wire_format_round_trips():
    s = say(text="line one\nline two")
    assert Say.model_validate_json(s.model_dump_json()) == s


def test_stage_event_still_has_no_text_field():
    """The two channels stay apart: free text lives in Say only."""
    assert "text" not in StageEvent.model_fields
    assert "text" in Say.model_fields


# --- the short bubble text -----------------------------------------------------------------------


def test_short_text_is_left_alone_when_short():
    assert shorten("Checking") == "Checking"


def test_long_text_is_cut_at_a_word_boundary_with_an_ellipsis():
    words = "what does the Juniper Cafe owe us for the month of October including late fees " * 3
    out = shorten(words)
    assert out.endswith("…") and len(out) <= 121
    assert not out[:-1].endswith(" ") and out[:-1] in words


def test_newlines_and_runs_of_spaces_become_single_spaces():
    assert shorten("a\n\nb   c\t d") == "a b c d"


def test_a_single_very_long_word_is_hard_cut():
    out = shorten("z" * 500)
    assert out == "z" * 120 + "…"


def test_shorten_of_nothing_is_nothing():
    assert shorten("") == "" and shorten("   \n ") == ""


# --- tool phrases --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "phrase"),
    [
        ("list_payments", "Looking up payments"),
        ("get_client", "Looking up client"),
        ("compute_balance", "Working out balance"),
        ("propose_task_update", "Preparing a proposal"),
        ("propose_payment_correction", "Preparing a proposal"),
        ("brand_new_tool", "Using brand_new_tool"),
    ],
)
def test_known_tool_shapes_become_phrases(tool, phrase):
    assert tool_phrase(tool) == phrase


def test_a_tool_name_that_is_not_an_identifier_never_becomes_a_phrase():
    assert tool_phrase(f"list_{SECRET}") == "Using unknown_tool"
    assert tool_phrase("") == "Using unknown_tool"


def test_phrases_are_short_and_plain():
    for tool in ("list_" + "x" * 26, "x" * 32, "propose_" + "y" * 20):
        phrase = tool_phrase(tool)
        assert len(phrase) <= 40 and "\n" not in phrase
