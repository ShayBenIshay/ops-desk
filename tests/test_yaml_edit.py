import datetime
import difflib

import pytest
import yaml

from opsdesk.yaml_edit import EditError, edit_entry, supported_ids

BLOCK = """\
# tasks for the studio

- id: s-1
  client_ref: acme
  title: Plan the thing
  status: open
  blocked_by: null
  created: 2026-10-01
  done: null
  notes: |
    PLAN: do it
    Steps: one
      - nested
    # not a comment
    https://x.test/a

    after blank

- title: Second
  id: s-2
  client_ref: acme
  status: blocked
  blocked_by: "waiting on x"
  notes: >
    folded text
    continues here

# a section comment
- id: s-3
  client_ref: acme
  title: Third
  status: open
"""

FLOW = (
    "- {id: f-1, client_ref: acme, title: Flow one, status: open, notes: short, done: null}\n"
    "- {id: f-2, client_ref: acme, title: Flow two, status: open}  # trailing comment\n"
)


def changed(old, new):
    """(removed lines, added lines) between two texts, as a line diff."""
    d = list(difflib.ndiff(old.splitlines(), new.splitlines()))
    return (
        [x[2:] for x in d if x.startswith("- ")],
        [x[2:] for x in d if x.startswith("+ ")],
    )


def entry(text, wanted):
    return next(e for e in yaml.safe_load(text) if e["id"] == wanted)


def edit(text, wanted, sets=None, note=None):
    return edit_entry(text, "id", wanted, sets or {}, note)


# --- scalar fields in block entries ------------------------------------------------------------


def test_setting_a_field_changes_only_its_own_line():
    new = edit(BLOCK, "s-1", {"status": "in-progress"})
    assert changed(BLOCK, new) == (["  status: open"], ["  status: in-progress"])
    assert entry(new, "s-1")["status"] == "in-progress"


def test_setting_several_fields_replaces_each_in_place():
    new = edit(BLOCK, "s-1", {"status": "done", "done": datetime.date(2026, 11, 5)})
    removed, added = changed(BLOCK, new)
    assert removed == ["  status: open", "  done: null"]
    assert added == ["  status: done", "  done: 2026-11-05"]
    assert entry(new, "s-1")["done"] == datetime.date(2026, 11, 5)


def test_the_id_need_not_be_the_first_key():
    new = edit(BLOCK, "s-2", {"status": "open", "blocked_by": None})
    assert entry(new, "s-2")["status"] == "open" and entry(new, "s-2")["blocked_by"] is None
    assert changed(BLOCK, new)[0] == ["  status: blocked", '  blocked_by: "waiting on x"']


def test_a_missing_key_is_added_at_the_end_of_the_entry_not_after_a_comment():
    new = edit(BLOCK, "s-2", {"done": datetime.date(2026, 11, 5)})
    removed, added = changed(BLOCK, new)
    assert removed == [] and added == ["  done: 2026-11-05"]
    lines = new.splitlines()
    assert lines.index("  done: 2026-11-05") < lines.index("# a section comment")
    assert entry(new, "s-2")["done"] == datetime.date(2026, 11, 5)


def test_a_new_key_goes_before_a_trailing_keep_chomped_note_so_the_note_is_unchanged():
    text = (
        "- id: k-1\n  client_ref: a\n  title: t\n  status: open\n"
        "  notes: |+\n    kept\n    note\n\n\n"
        "- id: k-2\n  client_ref: a\n  title: t\n  status: open\n"
    )
    new = edit(text, "k-1", {"blocked_by": "waiting"})
    assert entry(new, "k-1")["notes"] == entry(text, "k-1")["notes"] == "kept\nnote\n\n\n"
    assert entry(new, "k-1")["blocked_by"] == "waiting"
    assert changed(text, new) == ([], ["  blocked_by: waiting"])
    # and a first note on such an entry would also have to go before it; here notes exist, so
    # appending rewrites the key and must still keep the old text as its prefix
    appended = edit(text, "k-1", note="more")
    assert entry(appended, "k-1")["notes"].startswith("kept\nnote")
    assert "more" in entry(appended, "k-1")["notes"]


def test_the_last_entry_of_a_file_without_a_trailing_newline_can_gain_a_key():
    text = BLOCK.rstrip("\n")
    new = edit(text, "s-3", {"blocked_by": "waiting"})
    assert entry(new, "s-3")["blocked_by"] == "waiting"
    assert new.endswith("blocked_by: waiting\n")


def test_values_with_special_characters_round_trip():
    for value in ['say "hi": {x} #1', "it's", "שלום עולם", "true", "123", " padded ", "a\nb"]:
        new = edit(BLOCK, "s-3", {"blocked_by": value})
        assert entry(new, "s-3")["blocked_by"] == value


def test_a_value_that_was_a_multi_line_block_is_replaced_whole():
    new = edit(BLOCK, "s-2", {"blocked_by": "now one line"})
    assert entry(new, "s-2")["blocked_by"] == "now one line"
    assert "folded text" in entry(new, "s-2")["notes"]  # neighbouring key untouched


# --- appending to notes ------------------------------------------------------------------------


def test_appending_to_a_literal_note_only_adds_lines():
    new = edit(BLOCK, "s-1", note="Decision: ship it\nNEXT: tell the client")
    removed, added = changed(BLOCK, new)
    assert removed == []
    assert [x for x in added if x] == ["    Decision: ship it", "    NEXT: tell the client"]
    notes = entry(new, "s-1")["notes"]
    assert notes.startswith(entry(BLOCK, "s-1")["notes"].rstrip())
    assert "Decision: ship it\nNEXT: tell the client" in notes


def test_appending_to_a_folded_note_only_adds_lines():
    new = edit(BLOCK, "s-2", note="one more thing")
    assert changed(BLOCK, new)[0] == []
    notes = entry(new, "s-2")["notes"]
    assert notes.startswith("folded text continues here") and "one more thing" in notes


def test_appending_a_note_with_blank_lines_and_colon_lines_stays_inside_the_note():
    text = "First para\n\nSteps: a\n# heading-like\n- item"
    new = edit(BLOCK, "s-1", note=text)
    assert entry(new, "s-1")["notes"].rstrip().endswith(text)
    assert entry(new, "s-1")["status"] == "open"  # nothing leaked into the entry's fields


def test_the_first_note_on_an_entry_without_notes_creates_the_key():
    new = edit(BLOCK, "s-3", note="hello")
    assert entry(new, "s-3")["notes"] == "hello"
    new = edit(BLOCK, "s-3", note="a\nb")
    assert entry(new, "s-3")["notes"] == "a\nb"


def test_a_short_plain_note_is_extended_as_a_new_paragraph():
    new = edit(FLOW, "f-1", note="more")
    assert entry(new, "f-1")["notes"] == "short\n\nmore"
    block = BLOCK.replace("  notes: >\n    folded text\n    continues here\n", "  notes: brief\n")
    new = edit(block, "s-2", note="more")
    assert entry(new, "s-2")["notes"] == "brief\n\nmore"


def test_a_multi_line_value_never_turns_a_one_line_flow_entry_into_several_lines():
    new = edit(FLOW, "f-1", note="para one\n\npara two")
    assert new.count("\n") == FLOW.count("\n")
    assert entry(new, "f-1")["notes"] == "short\n\npara one\n\npara two"
    new = edit(FLOW, "f-1", {"title": "a\nb"})
    assert new.count("\n") == FLOW.count("\n") and entry(new, "f-1")["title"] == "a\nb"


def test_flow_scalar_is_always_one_line():
    from opsdesk.yaml_edit import flow_scalar

    for value in [
        "x",
        "a\nb",
        "a\n\nb",
        "  lead",
        "trail  ",
        "a: b",
        "# c",
        "שלום\nעולם",
        "x" * 500,
    ]:
        assert "\n" not in flow_scalar(value)
        assert yaml.safe_load("{k: " + flow_scalar(value) + "}")["k"] == value


@pytest.mark.parametrize("header", ["|+", "|-", "|2", ">-", "| # comment"])
def test_other_block_scalar_styles_are_extended_too(header):
    text = (
        f"- id: z-1\n  client_ref: a\n  title: t\n  status: open\n  notes: {header}\n    old line\n"
    )
    new = edit(text, "z-1", note="added")
    notes = entry(new, "z-1")["notes"]
    assert notes.startswith("old line") and "added" in notes


def test_a_null_note_is_replaced_by_the_new_text():
    text = "- id: z-1\n  client_ref: a\n  title: t\n  status: open\n  notes: null\n"
    assert entry(edit(text, "z-1", note="hi"), "z-1")["notes"] == "hi"


def test_hebrew_notes_round_trip():
    new = edit(BLOCK, "s-1", note="שלום עולם\nשורה שנייה")
    assert "שלום עולם\nשורה שנייה" in entry(new, "s-1")["notes"]


# --- line endings and flow entries -------------------------------------------------------------


def test_crlf_files_stay_crlf():
    crlf = BLOCK.replace("\n", "\r\n")
    new = edit(crlf, "s-1", {"status": "done", "done": datetime.date(2026, 11, 5)}, note="x\ny")
    assert new.count("\n") == new.count("\r\n")
    assert entry(new, "s-1")["status"] == "done"


def test_a_one_line_flow_entry_is_still_editable():
    new = edit(FLOW, "f-1", {"status": "in-progress"})
    assert entry(new, "f-1")["status"] == "in-progress"
    assert changed(FLOW, new)[0] == [FLOW.splitlines()[0]]


# --- what is refused ---------------------------------------------------------------------------


def test_an_unknown_id_returns_none():
    assert edit(BLOCK, "nope", {"status": "open"}) is None


def test_a_duplicated_id_is_refused():
    with pytest.raises(EditError, match="more than one"):
        edit(BLOCK + BLOCK.split("# a section comment\n")[1], "s-3", {"status": "done"})


def test_a_flow_entry_with_a_trailing_comment_is_refused():
    with pytest.raises(EditError, match="by hand"):
        edit(FLOW, "f-2", {"status": "done"})


def test_an_entry_whose_first_key_is_on_its_own_line_is_refused():
    text = "-\n  id: q-1\n  status: open\n"
    with pytest.raises(EditError, match="by hand"):
        edit(text, "q-1", {"status": "done"})


# --- the safety net ----------------------------------------------------------------------------


def test_the_result_is_always_checked_against_the_original():
    """Every entry other than the target is byte-for-byte what it was, and so is every line of
    the target outside the requested fields."""
    for wanted in ("s-1", "s-2", "s-3"):
        new = edit(BLOCK, wanted, {"status": "in-progress"}, note="n")
        old_entries, new_entries = yaml.safe_load(BLOCK), yaml.safe_load(new)
        for o, n in zip(old_entries, new_entries, strict=True):
            if o["id"] != wanted:
                assert o == n


def test_an_edit_that_cannot_be_proven_limited_is_refused(monkeypatch):
    import opsdesk.yaml_edit as ye

    # Sabotage the block editor so it also changes the title; the net must catch it.
    real = ye._edit_block

    def sloppy(lines, span, key_indent, sets, note, nl):
        out = real(lines, span, key_indent, sets, note, nl)
        return [ln.replace("Plan the thing", "Plan the OTHER thing") for ln in out]

    monkeypatch.setattr(ye, "_edit_block", sloppy)
    with pytest.raises(EditError, match="by hand"):
        edit(BLOCK, "s-1", {"status": "in-progress"})


# --- editing an entry by position (for files whose entries have no id) --------------------------

NO_IDS_BLOCK = """\
# ledger
- client_ref: a
  date: 2026-06-03
  amount:
    amount: 100
    currency: ILS
  confirmed: false
  note: "first"

# two
- client_ref: b
  date: 2026-07
  amount: {amount: 200, currency: ILS}
  confirmed: false
  note: second
"""

NO_IDS_FLOW = (
    "- {client_ref: a, date: 2026-06-03, amount: {amount: 100, currency: ILS}, confirmed: false}\n"
    "- {client_ref: b, date: 2026-07, amount: {amount: 200, currency: ILS}, confirmed: false}\n"
)


@pytest.mark.parametrize("text", [NO_IDS_BLOCK, NO_IDS_FLOW])
def test_an_entry_can_be_edited_by_its_position(text):
    from opsdesk.yaml_edit import edit_entry_at

    new = edit_entry_at(text, 2, {"confirmed": True})
    before, after = yaml.safe_load(text), yaml.safe_load(new)
    assert after[0] == before[0]  # the neighbour is untouched
    assert after[1]["confirmed"] is True
    assert {k: v for k, v in after[1].items() if k != "confirmed"} == {
        k: v for k, v in before[1].items() if k != "confirmed"
    }


def test_a_positional_edit_changes_only_that_line_in_block_files():
    from opsdesk.yaml_edit import edit_entry_at

    new = edit_entry_at(NO_IDS_BLOCK, 1, {"confirmed": True, "date": datetime.date(2026, 6, 20)})
    assert changed(NO_IDS_BLOCK, new) == (
        ["  date: 2026-06-03", "  confirmed: false"],
        ["  date: 2026-06-20", "  confirmed: true"],
    )


def test_a_month_level_date_can_be_set_by_position():
    from opsdesk.yaml_edit import edit_entry_at

    new = edit_entry_at(NO_IDS_BLOCK, 1, {"date": "2026-06"})
    assert yaml.safe_load(new)[0]["date"] == "2026-06"
    assert changed(NO_IDS_BLOCK, new)[1] == ["  date: 2026-06"]


def test_a_date_is_written_quoted_when_the_entry_quotes_its_date():
    from opsdesk.yaml_edit import edit_entry_at

    text = NO_IDS_BLOCK.replace("date: 2026-06-03", 'date: "2026-06-03"')
    new = edit_entry_at(text, 1, {"date": datetime.date(2026, 6, 20)})
    assert changed(text, new)[1] == ['  date: "2026-06-20"']
    new = edit_entry_at(text, 1, {"date": "2026-06"})  # a month-level date follows suit
    assert changed(text, new)[1] == ['  date: "2026-06"']
    assert yaml.safe_load(new)[0]["date"] == "2026-06"
    bare = edit_entry_at(NO_IDS_BLOCK, 1, {"date": datetime.date(2026, 6, 20)})
    assert changed(NO_IDS_BLOCK, bare)[1] == ["  date: 2026-06-20"]


def test_a_position_out_of_range_returns_none():
    from opsdesk.yaml_edit import edit_entry_at

    assert edit_entry_at(NO_IDS_BLOCK, 3, {"confirmed": True}) is None
    assert edit_entry_at(NO_IDS_BLOCK, 0, {"confirmed": True}) is None


# --- double-quoted, wrapped prose notes: the house style of the real tasks file ---------------

DQ = """\
- id: d-1
  client_ref: acme
  title: "A title"
  notes:
    "Genuinely missing, not just an unmigrated record - also absent from the
    sheet. Work exists in the branch (large PR since July), reconstruct from
    history once a dedicated session is set aside. User asked to be reminded."
  status: open
  blocked_by: null
  created: "2026-09-09"
  done: null

- id: d-2
  client_ref: acme
  title: "Same-line quote"
  notes: "Starts on the header line and
    continues here."
  status: done
  created: "2026-09-01"
  done: "2026-09-10"

- id: d-3
  client_ref: acme
  title: "Short"
  notes: "short note"
  status: open
  created: "2026-09-02"

- id: d-4
  client_ref: acme
  title: "Empty"
  notes: ""
  status: open
"""

D1_LAST = '    history once a dedicated session is set aside. User asked to be reminded."'


def test_a_double_quoted_note_is_extended_in_place_changing_only_its_last_line():
    new = edit(DQ, "d-1", note="Checked on 2026-11-05.")
    removed, added = changed(DQ, new)
    assert removed == [D1_LAST]
    assert added == [D1_LAST[:-1], "", '    Checked on 2026-11-05."']
    assert entry(new, "d-1")["notes"] == entry(DQ, "d-1")["notes"] + "\nChecked on 2026-11-05."


def test_a_note_whose_quote_opens_on_the_key_line_is_extended_too():
    new = edit(DQ, "d-2", note="More.")
    removed, added = changed(DQ, new)
    assert removed == ['    continues here."']
    assert added == ["    continues here.", "", '    More."']
    assert entry(new, "d-2")["notes"] == "Starts on the header line and continues here.\nMore."


def test_a_one_line_quoted_note_is_extended():
    new = edit(DQ, "d-3", note="Checked.")
    removed, added = changed(DQ, new)
    assert removed == ['  notes: "short note"']
    assert added == ['  notes: "short note', "", '    Checked."']
    assert entry(new, "d-3")["notes"] == "short note\nChecked."


def test_an_empty_quoted_note_is_replaced_by_the_new_text():
    new = edit(DQ, "d-4", note="First note.")
    assert changed(DQ, new)[0] == ['  notes: ""']
    assert entry(new, "d-4")["notes"] == "First note."


@pytest.mark.parametrize(
    "text",
    [
        'He said "hi" and left a back\\slash',
        "שלום עולם: בדיקה",
        "tab\there and # hash and key: value",
        "p1\n\np2",
        "line one\nline two",
        'ends with a quote "',
    ],
)
def test_awkward_note_text_round_trips_exactly(text):
    new = edit(DQ, "d-1", note=text)
    assert entry(new, "d-1")["notes"] == entry(DQ, "d-1")["notes"] + "\n" + text
    assert yaml.safe_load(new)[1] == yaml.safe_load(DQ)[1]  # neighbours untouched


def test_long_text_is_wrapped_to_the_files_width_without_changing_its_value():
    text = " ".join(f"word{i}" for i in range(80))
    new = edit(DQ, "d-1", note=text)
    added = changed(DQ, new)[1]
    assert max(len(ln) for ln in added) <= 80 and len(added) > 4
    assert entry(new, "d-1")["notes"] == entry(DQ, "d-1")["notes"] + "\n" + text


def test_a_closing_quote_on_its_own_line_is_handled():
    text = (
        '- id: q-1\n  client_ref: a\n  title: t\n  notes:\n    "one\n    two\n    "\n'
        "  status: open\n"
    )
    new = edit(text, "q-1", note="three")
    assert (
        entry(new, "q-1")["notes"].startswith("one two") and "three" in entry(new, "q-1")["notes"]
    )


def test_quoted_notes_in_a_crlf_file_stay_crlf():
    new = edit(DQ.replace("\n", "\r\n"), "d-1", note="x\ny")
    assert new.count("\n") == new.count("\r\n")


def test_dates_are_written_quoted_when_the_entry_quotes_its_dates():
    new = edit(DQ, "d-1", {"status": "done", "done": datetime.date(2026, 11, 5)})
    assert changed(DQ, new)[1] == ["  status: done", '  done: "2026-11-05"']
    new = edit(DQ, "d-2", {"done": datetime.date(2026, 11, 6)})
    assert changed(DQ, new)[1] == ['  done: "2026-11-06"']


def test_dates_stay_bare_when_the_entry_does_not_quote_them():
    new = edit(BLOCK, "s-1", {"status": "done", "done": datetime.date(2026, 11, 5)})
    assert "  done: 2026-11-05" in changed(BLOCK, new)[1]


# --- a seeded fuzz over messy, realistic files -------------------------------------------------

NOTE_LINES = [
    "PLAN: do it",
    "Steps: one",
    "  - nested item",
    "# not a comment",
    "https://x.test/a?b=c#d",
    "",
    "- dash line",
    "key: value: more",
    "שלום עולם",
    "tab\tseparated",
    "trailing spaces   ",
    "'quoted' and \"double\"",
]


def make_messy_file(seed, count=20, crlf=False, final_newline=True):
    import random

    rnd = random.Random(seed)
    parts = []
    for n in range(count):
        fields = {
            "client_ref": "acme",
            "title": rnd.choice(["Plain title", '"Title: with colon"', '"Quoted # title"', "שלום"]),
            "status": rnd.choice(["open", "in-progress", "blocked", "done"]),
            "created": "2026-10-01",
        }
        if rnd.random() < 0.7:
            fields["blocked_by"] = rnd.choice(["null", '"waiting on x"', "later"])
        if rnd.random() < 0.5:
            fields["done"] = rnd.choice(["null", "2026-10-12"])
        keys = list(fields)
        rnd.shuffle(keys)
        keys.insert(rnd.randrange(len(keys) + 1), "id")
        fields["id"] = f"e-{n}"
        lines = []
        for key in keys:
            lines.append(f"{key}: {fields[key]}")
        style = rnd.choice(
            ["none", "null", "plain", "quoted", "|", "|-", "|+", ">", "|2", "dq", "dq", "dq-same"]
        )
        if style in ("dq", "dq-same"):
            words = [
                "alpha",
                "beta:",
                "https://x.test/a",
                "#hash",
                '\\"q\\"',
                "שלום",
                "- dash",
                "k:",
            ]
            rows = [
                " ".join(rnd.choice(words) for _ in range(rnd.randrange(2, 7))) for _ in range(3)
            ]
            if style == "dq":
                block = ["notes:", '  "' + rows[0], "  " + rows[1], "  " + rows[2] + '"']
            else:
                block = ['notes: "' + rows[0], "  " + rows[1], "  " + rows[2] + '"']
            lines.insert(rnd.randrange(len(lines) + 1), "\n".join(block))
        elif style in ("plain", "quoted", "null"):
            value = {"plain": "short note", "quoted": '"quoted: note"', "null": "null"}[style]
            lines.insert(rnd.randrange(len(lines) + 1), f"notes: {value}")
        elif style != "none":
            body = ["first line"] + [rnd.choice(NOTE_LINES) for _ in range(rnd.randrange(1, 7))]
            pad = "     " if style == "|2" else "    "
            block = [f"notes: {style}"] + [(pad + ln) if ln else "" for ln in body]
            if style == "|+":
                block += ["", ""]
            lines.insert(rnd.randrange(len(lines) + 1), "\n".join(block))
        flat = "\n".join(lines).split("\n")
        # the first key sits on the dash line; if the notes block landed first, keep it valid
        entry = "- " + flat[0] + "".join("\n  " + ln if ln else "\n" for ln in flat[1:])
        entry = "\n".join(
            ln if not ln.startswith("  notes:") and not ln.startswith("- notes:") else ln
            for ln in entry.split("\n")
        )
        parts.append(entry)
        parts.append("\n" * rnd.randrange(1, 4))
        if rnd.random() < 0.2:
            parts.append(f"# section {n}\n")
    text = "".join(p if p.endswith("\n") else p + "\n" for p in parts)
    text = text.rstrip("\n") + ("\n" if final_newline else "")
    return text.replace("\n", "\r\n") if crlf else text


def spans_text(text):
    lines = text.splitlines(keepends=True)
    from opsdesk.yaml_edit import entry_spans

    return {s.entry["id"]: "".join(lines[s.start : s.end]) for s in entry_spans(lines) if s.entry}


@pytest.mark.parametrize("seed", range(5))
@pytest.mark.parametrize("crlf", [False, True])
def test_every_entry_of_a_messy_file_can_be_edited_without_disturbing_the_rest(seed, crlf):
    import random

    text = make_messy_file(seed, crlf=crlf, final_newline=seed % 2 == 0)
    before = spans_text(text)
    assert len(before) == 20, "the generator must produce a file the parser fully understands"
    rnd = random.Random(seed)
    for wanted in before:
        sets = {}
        if rnd.random() < 0.7:
            sets["status"] = rnd.choice(["open", "blocked", "done"])
        if rnd.random() < 0.4:
            sets["blocked_by"] = rnd.choice([None, "new reason: x", "a\nb"])
        if rnd.random() < 0.3:
            sets["done"] = datetime.date(2026, 11, 5)
        note = rnd.choice([None, "added", "two\nlines: yes", "para\n\n# h\n- i"])
        if not sets and note is None:
            sets["status"] = "open"
        new = edit(text, wanted, sets, note)
        assert new is not None
        after = spans_text(new)
        assert after.keys() == before.keys()
        for other in before:
            if other != wanted:
                assert after[other] == before[other], f"{other} was disturbed"
        assert new.count("\n") - new.count("\r\n") == (0 if crlf else new.count("\n"))
        parsed = {e["id"]: e for e in yaml.safe_load(new)}
        for key, value in sets.items():
            assert parsed[wanted][key] == value


# --- which entries are editable ----------------------------------------------------------------


def test_supported_ids_splits_editable_from_not():
    editable, other = supported_ids(BLOCK + FLOW, "id")
    assert editable == ["s-1", "s-2", "s-3", "f-1"]
    assert other == ["f-2"]
