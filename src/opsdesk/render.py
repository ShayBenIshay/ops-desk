"""What the terminal commands (`ask`, `chat`) print: model text made safe, and the cost footer."""

from __future__ import annotations

import unicodedata
from decimal import Decimal

from opsdesk.agent.loop import AgentResult

# Explicit bidi embeddings and overrides can make text read differently from what it says.
# Ordinary bidi marks (needed for Hebrew and Arabic) are left alone.
_BIDI_FORCING = {chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A))}


def clean_text(text: str) -> str:
    """Model text (and record text) with terminal control characters removed.

    A planted note can make a model repeat escape sequences that recolor, move or clear the
    terminal, or fake a prompt line. Newlines and tabs stay; everything else in the control
    category goes (ESC included, so only harmless literal text is left of a sequence).
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(
        ch
        for ch in text
        if ch in "\n\t" or (unicodedata.category(ch) != "Cc" and ch not in _BIDI_FORCING)
    )


def money(value: Decimal | None) -> str:
    return f"${value:.4f}" if value is not None else "cost unknown"


def footer(result: AgentResult, session_cost: Decimal | None = None) -> str:
    parts = [
        f"trace {result.trace_id}",
        f"{result.turns} turns, {result.tool_calls} tool calls",
        money(result.cost_usd),
    ]
    if session_cost is not None:
        parts.append(f"session {money(session_cost)}")
    return "[" + " | ".join(parts) + "]"


def model_error_message(exc: Exception) -> str | None:
    """Text for a failed model call, or None when ``exc`` is not one (that is a bug: re-raise)."""
    from anthropic import AnthropicError  # imported here: only commands that ask need the SDK

    # With no credentials at all the SDK raises a bare TypeError at request time, not an
    # AnthropicError. Match only that message: any other TypeError is a bug and must surface.
    if isinstance(exc, AnthropicError) or (
        isinstance(exc, TypeError) and "authentication method" in str(exc)
    ):
        return f"model call failed ({type(exc).__name__}): {exc}"
    return None
