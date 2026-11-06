"""The model boundary: one small interface, one real implementation, one scripted test double.

The loop never touches SDK objects. ``LLMResponse.content`` is kept opaque and handed back
verbatim in the next request (the API needs the assistant turn, including any thinking blocks,
returned unchanged); everything the loop needs is lifted out into plain fields.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Effort = Literal["low", "medium", "high", "xhigh", "max"]


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0  # uncached input only; cache reads/writes are counted separately
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cache_read_tokens + other.cache_read_tokens,
            self.cache_write_tokens + other.cache_write_tokens,
        )

    @property
    def total(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_read_tokens
            + self.cache_write_tokens
        )


@dataclass
class LLMResponse:
    content: list[Any]  # opaque: echoed back unchanged as the assistant message
    text: str
    tool_calls: list[ToolCall]
    stop_reason: str | None
    usage: Usage = field(default_factory=Usage)
    refusal_category: str | None = None
    refusal_explanation: str | None = None


class LLM(Protocol):
    model: str

    def complete(
        self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> LLMResponse: ...


# Models that reject ``output_config.effort`` with a 400, matched by prefix.
_NO_EFFORT = ("claude-haiku-4-5",)


def supports_effort(model: str) -> bool:
    return not model.startswith(_NO_EFFORT)


class AnthropicLLM:
    """Claude via the official SDK (``client.messages.create``)."""

    def __init__(
        self,
        model: str = "claude-sonnet-5-5",
        effort: Effort = "medium",
        max_tokens: int = 16_000,
        cache: bool = True,
        client: Any = None,
    ) -> None:
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.cache = cache
        if client is None:
            import anthropic

            client = anthropic.Anthropic()  # credentials come from the environment
        self._client = client

    def complete(
        self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> LLMResponse:
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": messages,
        }
        if supports_effort(self.model):  # the setting is ignored for models that reject it
            params["output_config"] = {"effort": self.effort}
        if tools:
            params["tools"] = tools
        if self.cache:
            # Caches the prefix (tools, system, history) so each loop turn re-reads the last one.
            params["cache_control"] = {"type": "ephemeral"}
        response = self._client.messages.create(**params)
        return _from_sdk(response)


def _from_sdk(response: Any) -> LLMResponse:
    blocks = list(response.content)
    usage = response.usage
    details = getattr(response, "stop_details", None)
    return LLMResponse(
        content=blocks,
        text="".join(b.text for b in blocks if b.type == "text"),
        tool_calls=[ToolCall(b.id, b.name, dict(b.input)) for b in blocks if b.type == "tool_use"],
        stop_reason=response.stop_reason,
        usage=Usage(
            input_tokens=usage.input_tokens or 0,
            output_tokens=usage.output_tokens or 0,
            cache_read_tokens=getattr(usage, "cache_read_input_tokens", None) or 0,
            cache_write_tokens=getattr(usage, "cache_creation_input_tokens", None) or 0,
        ),
        refusal_category=getattr(details, "category", None),
        refusal_explanation=getattr(details, "explanation", None),
    )
