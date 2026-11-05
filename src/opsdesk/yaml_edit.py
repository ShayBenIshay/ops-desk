"""Line-level edits to one entry of a YAML list file, leaving every other byte alone.

Data files are written and read by people, so an edit must not reformat them: notes, comments,
blank lines, key order and line endings all stay exactly as they were. This module finds one entry
by its lines, rewrites only the lines of the fields asked for, and then *proves* the result by
parsing both versions: every other entry must be identical, and the target must differ only in the
requested fields. If that cannot be shown, the edit is refused and the user changes it by hand.

Supported layouts: a one-line flow entry (``- {a: 1, b: 2}``) and a block entry whose first line is
``- key: value``. Messages here never contain data values.
"""

from __future__ import annotations

import datetime
import json
import re
import textwrap
from dataclasses import dataclass
from typing import Any

import yaml

_UNSUPPORTED = "this entry's layout is not one the editor can change safely; edit it by hand"
_UNPROVEN = "the edit could not be shown to change only the requested fields; edit it by hand"

_FLOW_ONE_LINE = re.compile(r"- \{.*\}\s*")
_DASH_KEY = re.compile(r"^-( +)([A-Za-z_][\w-]*):(?=\s|$)")
_BLOCK_HEADER = re.compile(r"\s*([|>])(-?)\s*(?:#.*)?")


class EditError(ValueError):
    """The edit cannot be made safely. The message is safe to show the model."""


@dataclass(frozen=True)
class Span:
    start: int  # index of the entry's first line
    end: int  # one past its last line; trailing blank lines are not part of the entry
    entry: Any  # the parsed entry (a dict), or None if the span does not parse as one


# --- finding entries ---------------------------------------------------------------------------


def _is_entry_start(line: str) -> bool:
    return line.startswith("- ") or line.rstrip("\r\n") == "-"


def _is_column_zero(line: str) -> bool:
    return bool(line.strip()) and line[0] not in " \t"


def entry_spans(lines: list[str]) -> list[Span]:
    """Where each top-level list entry lives. A block scalar cannot contain unindented text, so
    the first unindented line after an entry's start is always the start of whatever follows."""
    spans = []
    for i, line in enumerate(lines):
        if not _is_entry_start(line):
            continue
        end = next((k for k in range(i + 1, len(lines)) if _is_column_zero(lines[k])), len(lines))
        while end > i + 1 and not lines[end - 1].strip():
            end -= 1
        try:
            parsed = yaml.safe_load("".join(lines[i:end]))
        except yaml.YAMLError:
            parsed = None
        entry = parsed[0] if isinstance(parsed, list) and len(parsed) == 1 else None
        spans.append(Span(i, end, entry if isinstance(entry, dict) else None))
    return spans


def block_key_indent(first_line: str) -> int | None:
    """Column of an entry's keys if it is a block entry (``- key: value``), else None."""
    m = _DASH_KEY.match(first_line.rstrip("\r\n"))
    return len(m[1]) + 1 if m else None


def _matching(lines: list[str], id_key: str, wanted: str) -> list[Span]:
    return [s for s in entry_spans(lines) if s.entry is not None and s.entry.get(id_key) == wanted]


def find_entry(text: str, id_key: str, wanted: str) -> dict[str, Any] | None:
    """The parsed entry whose ``id_key`` equals ``wanted``; None if there is none."""
    found = _matching(text.splitlines(keepends=True), id_key, wanted)
    if len(found) > 1:
        raise EditError("more than one entry has that id; the file needs checking")
    return dict(found[0].entry) if found else None


def supported_ids(text: str, id_key: str) -> tuple[list[str], list[str]]:
    """Ids of entries the editor can change, and of those it cannot."""
    lines = text.splitlines(keepends=True)
    editable: list[str] = []
    other: list[str] = []
    for span in entry_spans(lines):
        if span.entry is None or id_key not in span.entry:
            continue
        first = lines[span.start].rstrip("\r\n")
        one_line_flow = span.end - span.start == 1 and bool(_FLOW_ONE_LINE.fullmatch(first))
        ok = one_line_flow or bool(_DASH_KEY.match(first))
        (editable if ok else other).append(str(span.entry[id_key]))
    return editable, other


# --- rendering ---------------------------------------------------------------------------------


class _OneLineDumper(yaml.SafeDumper):
    """Writes any string containing a line break double-quoted with ``\\n`` escapes. PyYAML's
    default is a single-quoted scalar with a real line break inside, which would silently turn a
    one-line entry into several lines."""


def _represent_str(dumper: yaml.SafeDumper, data: str) -> yaml.ScalarNode:
    style = '"' if "\n" in data or "\r" in data else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)


_OneLineDumper.add_representer(str, _represent_str)


def flow_scalar(value: str) -> str:
    """One string as a YAML scalar that fits on a single line, safe for any characters."""
    out = yaml.dump(
        {"k": value},
        Dumper=_OneLineDumper,
        default_flow_style=True,
        width=10**6,
        allow_unicode=True,
    )
    return out.strip()[len("{k: ") : -1]


def _scalar(value: Any, date_quote: str = "") -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime.date):
        return f"{date_quote}{value.isoformat()}{date_quote}"
    if isinstance(value, str):
        if date_quote and re.fullmatch(r"\d{4}-\d{2}(-\d{2})?", value):
            return (
                f"{date_quote}{value}{date_quote}"  # a date-like text in a file that quotes dates
            )
        return flow_scalar(value)
    raise EditError("a value of an unsupported type was given")


def _date_quote(body: list[str], key_indent: int) -> str:
    """The quote character this entry puts around its dates (``"``, ``'`` or none), so a date we
    write looks like the ones already there."""
    for key in ("created", "done", "date"):
        region = _find_key(body, key, key_indent)
        if region is None:
            continue
        header = body[region[0]].rstrip("\r\n")
        value = header[header.index(f"{key}:") + len(key) + 1 :].strip()
        if value[:1] in ('"', "'"):
            return value[0]
    return ""


def _join_note(old: Any, text: str) -> str:
    return text if not old else str(old).rstrip("\n") + "\n\n" + text


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _prefix(key_indent: int, dash: bool) -> str:
    return "-" + " " * (key_indent - 1) if dash else " " * key_indent


_NOTE_WIDTH = 80  # wrap prose at the width the real files already use


def _dq_escape(text: str) -> str:
    """Escapes for the inside of a double-quoted YAML scalar (JSON's escapes are valid YAML)."""
    out = json.dumps(text, ensure_ascii=False)[1:-1]
    return (
        out.replace("\u0085", "\\u0085").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    )


def _dq_rows(text: str, indent: int) -> list[str]:
    """``text`` as the content rows of a double-quoted scalar, wrapped at spaces and indented.
    A line break in the value is a blank row, so wrapping never changes what the text says."""
    pad = " " * indent
    rows: list[str] = []
    for i, part in enumerate(text.split("\n")):
        if i:
            rows.append("")
        wrapped = textwrap.wrap(
            part,
            width=max(30, _NOTE_WIDTH - indent),
            break_long_words=False,
            break_on_hyphens=False,
            expand_tabs=False,  # never rewrite the user's characters: a tab stays a tab
            replace_whitespace=False,
        )
        rows.extend(pad + _dq_escape(chunk) for chunk in wrapped)
    return rows


def _literal_note_lines(text: str, key_indent: int, nl: str, dash: bool) -> list[str]:
    """A ``notes`` key as a literal block, which keeps every character (trailing spaces included).
    Used when existing note text has to be rewritten and must come out exactly as it went in."""
    prefix = _prefix(key_indent, dash)
    if "\n" not in text or text[:1] in " \t":
        return [f"{prefix}notes: {_scalar(text)}{nl}"]
    pad = " " * (key_indent + 2)
    return [f"{prefix}notes: |-{nl}", *[(pad + ln if ln else "") + nl for ln in text.split("\n")]]


def _note_lines(text: str, key_indent: int, nl: str, dash: bool) -> list[str]:
    """The lines of a new ``notes`` key, in the house style: wrapped, double-quoted prose."""
    prefix = _prefix(key_indent, dash)
    indent = key_indent + 2
    rows = _dq_rows(text, indent)
    if len(rows) == 1:
        return [f'{prefix}notes: "{rows[0].strip()}"{nl}']
    rows[0] = " " * indent + '"' + rows[0].lstrip(" ")
    rows[-1] += '"'
    return [f"{prefix}notes:{nl}", *[row + nl for row in rows]]


# --- editing -----------------------------------------------------------------------------------


def edit_entry(
    text: str, id_key: str, wanted: str, sets: dict[str, Any], append_note: str | None = None
) -> str | None:
    """Return ``text`` with the entry whose ``id_key`` is ``wanted`` changed, or None if there is
    no such entry. ``sets`` replaces scalar fields; ``append_note`` adds a paragraph to ``notes``
    without touching what is already there."""
    lines = text.splitlines(keepends=True)
    spans = entry_spans(lines)
    found = [
        i for i, s in enumerate(spans) if s.entry is not None and s.entry.get(id_key) == wanted
    ]
    if not found:
        return None
    if len(found) > 1:
        raise EditError("more than one entry has that id; the file needs checking")
    return _edit_at(text, lines, spans, found[0], sets, append_note)


def edit_entry_at(
    text: str, number: int, sets: dict[str, Any], append_note: str | None = None
) -> str | None:
    """Like ``edit_entry`` for files whose entries have no id: the entry is the ``number``-th
    one in the list (1-based). Returns None if the file has no such entry."""
    lines = text.splitlines(keepends=True)
    spans = entry_spans(lines)
    if not 1 <= number <= len(spans):
        return None
    return _edit_at(text, lines, spans, number - 1, sets, append_note)


def _edit_at(
    text: str,
    lines: list[str],
    spans: list[Span],
    index: int,
    sets: dict[str, Any],
    append_note: str | None,
) -> str:
    span = spans[index]
    if span.entry is None:
        raise EditError(_UNSUPPORTED)
    if append_note is not None:
        append_note = append_note.replace("\r\n", "\n").strip("\n")
        if not append_note.strip():
            raise EditError("the note to append is empty")
    nl = "\r\n" if "\r\n" in text else "\n"

    first = lines[span.start].rstrip("\r\n")
    if first.startswith("- {"):
        new_lines = _edit_flow(lines, span, sets, append_note)
    elif m := _DASH_KEY.match(first):
        new_lines = _edit_block(lines, span, len(m[1]) + 1, sets, append_note, nl)
    else:
        raise EditError(_UNSUPPORTED)

    new_text = "".join(new_lines)
    _verify(text, new_text, index, sets, append_note)
    return new_text


def _edit_flow(lines: list[str], span: Span, sets: dict[str, Any], note: str | None) -> list[str]:
    line = lines[span.start]
    if span.end - span.start != 1 or not _FLOW_ONE_LINE.fullmatch(line.rstrip("\r\n")):
        raise EditError(_UNSUPPORTED)  # several lines, or a trailing comment we would lose
    entry = dict(span.entry)
    entry.update(sets)
    if note is not None:
        entry["notes"] = _join_note(entry.get("notes"), note)
    dumped = yaml.dump(
        entry,
        Dumper=_OneLineDumper,
        default_flow_style=True,
        sort_keys=False,
        width=10**6,
        allow_unicode=True,
    ).strip()
    ending = line[len(line.rstrip("\r\n")) :]
    out = list(lines)
    out[span.start] = "- " + dumped + ending
    return out


def _find_key(body: list[str], key: str, key_indent: int) -> tuple[int, int] | None:
    """Line range of ``key`` within an entry: its own line plus any more-indented continuation
    (multi-line values) and blank lines inside it, but not blank lines after it."""
    plain = re.compile(rf"^ {{{key_indent}}}{re.escape(key)}:(?=\s|$)")
    dashed = re.compile(rf"^-( +){re.escape(key)}:(?=\s|$)")
    for idx, line in enumerate(body):
        on_dash = idx == 0 and (m := dashed.match(line)) and len(m[1]) + 1 == key_indent
        if on_dash or (idx > 0 and plain.match(line)):
            end = idx + 1
            while end < len(body) and (not body[end].strip() or _indent(body[end]) > key_indent):
                end += 1
            while end > idx + 1 and not body[end - 1].strip():
                end -= 1
            return idx, end
    return None


def _ensure_newline(body: list[str], nl: str) -> None:
    if body and not body[-1].endswith("\n"):
        body[-1] += nl


_KEEP_CHOMP = re.compile(r"[|>]\d*\+\d*\s*(?:#.*)?$")


def _insertion_point(body: list[str], key_indent: int) -> int:
    """Where a brand-new key goes: the end of the entry, except before a final ``|+`` block. A
    keep-chomped block counts its trailing blank lines as part of its value, so anything placed
    after them would silently shorten it."""
    key_line = re.compile(rf"^ {{{key_indent}}}[A-Za-z_][\w-]*:(?=\s|$)")
    last = max((i for i, ln in enumerate(body) if i == 0 or key_line.match(ln)), default=0)
    if last > 0 and _KEEP_CHOMP.search(body[last].rstrip("\r\n")):
        return last
    return len(body)


def _insert(body: list[str], new_lines: list[str], key_indent: int, nl: str) -> None:
    at = _insertion_point(body, key_indent)
    if at == len(body):
        _ensure_newline(body, nl)
    body[at:at] = new_lines


def _append_to_block_scalar(body: list[str], start: int, end: int, note: str, nl: str) -> bool:
    """Add the note as new lines at the end of an existing ``|`` or ``>`` notes block. Returns
    False (touching nothing) for any other style, so the caller rewrites the key instead."""
    header = body[start].rstrip("\r\n")
    rest = header[header.index("notes:") + len("notes:") :]
    if not _BLOCK_HEADER.fullmatch(rest):
        return False
    content = [ln for ln in body[start + 1 : end] if ln.strip()]
    if not content:
        return False
    pad = " " * _indent(content[0])
    if not body[end - 1].endswith("\n"):
        body[end - 1] += nl
    body[end:end] = [nl, *[(pad + ln if ln else "") + nl for ln in note.split("\n")]]
    return True


def _append_to_double_quoted(
    body: list[str], start: int, end: int, note: str, key_indent: int, nl: str
) -> bool:
    """Extend an existing double-quoted notes value in place: the old last line only loses its
    closing quote, then a blank row (a line break) and the wrapped new text follow, closed with a
    new quote. Returns False, touching nothing, if the value is not a plain double-quoted scalar."""
    header = body[start].rstrip("\r\n")
    inline = header[header.index("notes:") + len("notes:") :].strip()
    continuation = [ln for ln in body[start + 1 : end] if ln.strip()]
    opening = inline or (continuation[0].strip() if continuation else "")
    if not opening.startswith('"') or opening == '""':
        return False
    last = max(i for i in range(start, end) if body[i].strip())
    text = body[last].rstrip("\r\n").rstrip()
    if last == start and len(inline) < 2:
        return False
    slashes = len(text[:-1]) - len(text[:-1].rstrip("\\"))
    if not text.endswith('"') or slashes % 2:
        return False  # not closed by an unescaped quote
    indent = _indent(continuation[0]) if continuation else key_indent + 2
    rows = _dq_rows("\n" + note, indent)
    if not rows or not any(row.strip() for row in rows):
        return False
    ending = body[last][len(body[last].rstrip("\r\n")) :] or nl
    body[last] = text[:-1] + ending
    rows[-1] += '"'
    body[last + 1 : last + 1] = [row + nl for row in rows]
    return True


def _edit_block(
    lines: list[str],
    span: Span,
    key_indent: int,
    sets: dict[str, Any],
    note: str | None,
    nl: str,
) -> list[str]:
    body = list(lines[span.start : span.end])
    original_notes = span.entry.get("notes")
    quote = _date_quote(body, key_indent)

    for key, value in sets.items():
        rendered = _scalar(value, quote)
        region = _find_key(body, key, key_indent)
        if region is None:
            _insert(body, [f"{' ' * key_indent}{key}: {rendered}{nl}"], key_indent, nl)
        else:
            start, end = region
            prefix = _prefix(key_indent, dash=start == 0)
            body[start:end] = [f"{prefix}{key}: {rendered}{nl}"]

    if note is not None:
        region = _find_key(body, "notes", key_indent)
        if region is None:
            _insert(body, _note_lines(note, key_indent, nl, dash=False), key_indent, nl)
        else:
            start, end = region
            if not (
                _append_to_block_scalar(body, start, end, note, nl)
                or _append_to_double_quoted(body, start, end, note, key_indent, nl)
            ):
                combined = _join_note(original_notes, note)
                render = _literal_note_lines if original_notes else _note_lines
                body[start:end] = render(combined, key_indent, nl, dash=start == 0)

    return [*lines[: span.start], *body, *lines[span.end :]]


# --- the safety net ----------------------------------------------------------------------------


def _norm(text: str) -> str:
    return " ".join(text.split())


def _same(expected: Any, actual: Any) -> bool:
    """A date we set may be written quoted, in which case it parses back as its ISO string."""
    if isinstance(expected, datetime.date) and isinstance(actual, str):
        return actual == expected.isoformat()
    return actual == expected


def _verify(
    old_text: str,
    new_text: str,
    target: int,
    sets: dict[str, Any],
    note: str | None,
) -> None:
    """The edited entry (the ``target``-th in the list) differs only in the requested fields, and
    every other entry is identical."""
    try:
        old, new = yaml.safe_load(old_text), yaml.safe_load(new_text)
    except yaml.YAMLError as exc:
        raise EditError(_UNPROVEN) from exc
    if not (isinstance(old, list) and isinstance(new, list) and len(old) == len(new)):
        raise EditError(_UNPROVEN)
    for position, (before, after) in enumerate(zip(old, new, strict=True)):
        if position != target:
            if before != after:
                raise EditError(_UNPROVEN)
            continue
        if not isinstance(before, dict):
            raise EditError(_UNPROVEN)
        if not isinstance(after, dict) or not set(before) <= set(after):
            raise EditError(_UNPROVEN)
        for key in set(before) | set(after):
            if key in sets:
                if not _same(sets[key], after.get(key)):
                    raise EditError(_UNPROVEN)
            elif key == "notes" and note is not None:
                old_notes = str(before.get("notes") or "")
                new_notes = str(after.get("notes") or "")
                if not new_notes.startswith(old_notes.rstrip()) or _norm(note) not in _norm(
                    new_notes
                ):
                    raise EditError(_UNPROVEN)
            elif (key in before) != (key in after) or before.get(key) != after.get(key):
                raise EditError(_UNPROVEN)
