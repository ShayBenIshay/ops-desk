"""A scripted model for offline tests and evals: no network, no cost, fully deterministic."""

from __future__ import annotations

import itertools
import time
from collections.abc import Callable
from typing import Any

from opsdesk.agent.llm import LLMResponse, ToolCall, Usage

_ids = itertools.count(1)


def text_response(
    text: str, *, stop_reason: str = "end_turn", usage: Usage | None = None
) -> LLMResponse:
    return LLMResponse(
        content=[{"type": "text", "text": text}],
        text=text,
        tool_calls=[],
        stop_reason=stop_reason,
        usage=usage or Usage(input_tokens=100, output_tokens=20),
    )


def tool_response(
    *calls: tuple[str, dict[str, Any]], text: str = "", usage: Usage | None = None
) -> LLMResponse:
    tool_calls = [ToolCall(f"toolu_{next(_ids)}", name, args) for name, args in calls]
    content: list[Any] = [{"type": "text", "text": text}] if text else []
    content += [
        {"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in tool_calls
    ]
    return LLMResponse(
        content=content,
        text=text,
        tool_calls=tool_calls,
        stop_reason="tool_use",
        usage=usage or Usage(input_tokens=100, output_tokens=20),
    )


class ScriptedLLM:
    """Replays prepared responses in order and records every request it receives.

    An item may also be a callable ``(system, messages, tools) -> LLMResponse`` for tests that
    need to react to what the loop sent.
    """

    def __init__(
        self,
        responses: list[LLMResponse | Callable[..., LLMResponse]],
        model: str = "claude-sonnet-5-5",
        delay_s: float = 0.0,
    ) -> None:
        self.model = model
        self.delay_s = delay_s  # stands in for model latency, so a run can be watched live
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def complete(
        self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> LLMResponse:
        if self.delay_s:
            time.sleep(self.delay_s)
        self.calls.append({"system": system, "messages": list(messages), "tools": tools})
        if not self._responses:
            raise AssertionError("ScriptedLLM ran out of responses (the loop asked for more)")
        item = self._responses.pop(0)
        return item(system, messages, tools) if callable(item) else item
