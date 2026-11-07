"""The stage text channel: what was asked and answered, as ``Say`` records.

``StageEvent`` (``stage_events.py``) is text-free on purpose. Record text (a question, an answer,
a client name, an amount) travels only in this separate channel, and only when the ``stage.text``
setting is on. A ``Say`` holds cleaned, capped text; names stay plain identifiers (or ``you``).
The stage draws the text on a canvas and in a log built with ``textContent``, never as HTML.

Pure: no Flask, no I/O. ``shorten`` and ``tool_phrase`` make the short bubble text and the
"Looking up payments" phrases from fixed rules, with no model call.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from opsdesk.tracing.stage_events import ID, STAMP, _id, _stamp

SayKind = Literal["ask", "answer"]

SPEAKER = r"^(you|[a-z][a-z0-9_-]{0,31})$"
MAX_TEXT = 4000
BUBBLE_CHARS = 120
_CUT = " …[cut]"
_SPEAKER = re.compile(SPEAKER)
_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")

# Explicit bidi embeddings and overrides can make text read differently from what it says.
# Ordinary bidi marks (needed for Hebrew and Arabic) are left alone.
_BIDI_FORCING = {chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A))}


def clean(text: object) -> str:
    """Text with terminal control characters and forcing bidi marks removed, capped at MAX_TEXT.

    Same rule as ``render.clean_text`` (kept here so the tracing package does not import the
    terminal layer): newlines and tabs stay, every other control character goes.
    """
    if not isinstance(text, str):
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(
        ch
        for ch in text
        if ch in "\n\t" or (unicodedata.category(ch) != "Cc" and ch not in _BIDI_FORCING)
    )
    if len(text) > MAX_TEXT:
        text = text[: MAX_TEXT - len(_CUT)] + _CUT
    return text


def _speaker(raw: object) -> str:
    return raw if isinstance(raw, str) and _SPEAKER.match(raw) else "unknown"


class Say(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    v: Literal[1] = 1
    i: int = Field(ge=0)  # order within one run, shared with the run's StageEvents
    trace: str = Field(pattern=ID)
    span: str = Field(pattern=ID)  # the request span of the run this was said in
    ts: str = Field(pattern=STAMP)
    kind: SayKind
    speaker: str = Field(pattern=SPEAKER)
    to: str = Field(pattern=SPEAKER)
    text: str = Field(max_length=MAX_TEXT)  # the one free-text field; always passed through clean

    @classmethod
    def make(cls, i: int, kind: str, **raw: Any) -> Say:
        """Build a record from raw values; ids, names and text are made safe on the way in."""
        if kind not in ("ask", "answer"):
            raise ValueError(f"unknown say kind '{kind}'")
        return cls(
            i=i,
            kind=kind,
            trace=_id(raw.get("trace")),
            span=_id(raw.get("span")),
            ts=_stamp(raw.get("ts")),
            speaker=_speaker(raw.get("speaker")),
            to=_speaker(raw.get("to")),
            text=clean(raw.get("text")),
        )


def shorten(text: str, limit: int = BUBBLE_CHARS) -> str:
    """The short text for a bubble: one line, cut at a word boundary, with an ellipsis."""
    flat = " ".join(text.split())
    if len(flat) <= limit:
        return flat
    cut = flat[:limit]
    boundary = cut.rfind(" ")
    if boundary > 0 and flat[limit] != " ":
        cut = cut[:boundary]
    return cut.rstrip() + "…"


def tool_phrase(tool: str) -> str:
    """A human phrase for a tool step, from its name.

    A name that is not a plain identifier (a model can invent a tool name) gets the generic
    ``unknown_tool`` and never a phrase of its own.
    """
    name = tool if isinstance(tool, str) and _NAME.match(tool) else "unknown_tool"
    if name.startswith("propose_"):
        return "Preparing a proposal"
    for prefix, verb in (
        ("list_", "Looking up"),
        ("get_", "Looking up"),
        ("compute_", "Working out"),
    ):
        if name.startswith(prefix) and len(name) > len(prefix):
            return f"{verb} {name[len(prefix) :].replace('_', ' ')}"
    return f"Using {name}"
