"""The tool-calling loop, written by hand on the plain Messages API.

    ask -> model -> [tool_use?] -> run tools (policy-checked, traced) -> tool_result -> model ...

The loop ends when the model stops asking for tools, or when a guard trips: turn limit, cost or
token budget, refusal, or a cut-off response. It never raises for those; it returns a result whose
``status`` says what happened. Only a failing model call (network, auth) propagates.
"""

from __future__ import annotations

import contextvars
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from opsdesk.agent.llm import LLM, LLMResponse, ToolCall, Usage
from opsdesk.agent.prompts import build_system_prompt
from opsdesk.agent.spend import Spend, reset_current_spend, set_current_spend
from opsdesk.gateway import Gateway
from opsdesk.tools.registry import ToolRegistry, ToolResult
from opsdesk.tracing.tracer import Span, Tracer, args_hash

Status = Literal["ok", "max_turns", "budget", "refusal", "max_tokens", "error"]


@dataclass
class AgentConfig:
    name: str = "main"
    max_turns: int = 10
    max_cost_usd: Decimal | None = None
    max_total_tokens: int | None = None
    allowed_tools: set[str] | None = None  # None = every registered tool
    max_parallel_tools: int = 8
    role: str = "assistant"  # which system prompt: see ``agent/prompts.py``


@dataclass
class AgentResult:
    status: Status
    text: str
    turns: int
    tool_calls: int
    usage: Usage
    cost_usd: Decimal | None  # None if any model call had no configured price
    trace_id: str
    detail: str | None = None  # human-readable reason when status != "ok"
    messages: list[dict[str, Any]] = field(default_factory=list)


class Agent:
    def __init__(
        self,
        llm: LLM,
        registry: ToolRegistry,
        tracer: Tracer,
        *,
        business_name: str,
        self_slug: str,
        gateway: Gateway | None = None,
        config: AgentConfig | None = None,
        today: date | None = None,
    ) -> None:
        self.llm = llm
        self.registry = registry
        self.tracer = tracer
        self.gateway = gateway
        self.config = config or AgentConfig()
        self.business_name = business_name
        self.self_slug = self_slug
        self.today = today
        if self.config.max_cost_usd is not None and llm.model not in tracer.prices.models:
            # A budget we cannot measure is a budget we cannot enforce: refuse to pretend.
            raise ValueError(
                f"cannot enforce max_cost_usd: no price configured for model '{llm.model}'"
            )

    # --- public ---------------------------------------------------------------------------

    def run(self, question: str) -> AgentResult:
        spend = Spend()  # what agents this one delegates to spend during this request
        token = set_current_spend(spend)
        try:
            return self._run(question, spend)
        finally:
            reset_current_spend(token)

    def _run(self, question: str, spend: Spend) -> AgentResult:
        cfg = self.config
        system = build_system_prompt(
            self.business_name, self.self_slug, self.today or date.today(), cfg.role
        )
        tools = self.registry.definitions(cfg.allowed_tools)
        messages: list[dict[str, Any]] = [{"role": "user", "content": question}]

        usage = Usage()  # this agent's own model calls
        cost: Decimal | None = Decimal(0)
        tool_calls = 0
        turns = 0

        def total_usage() -> Usage:
            return usage + spend.usage

        def total_cost() -> Decimal | None:
            return cost + spend.cost if cost is not None and spend.cost is not None else None

        with self.tracer.span(
            "request", cfg.name, self._label(question), stage_text=question
        ) as request:

            def finish(status: Status, text: str = "", detail: str | None = None) -> AgentResult:
                request.meta.update(status=status, turns=turns)
                # For the stage transcript only (never in the trace): the answer, or a fixed
                # phrase when the run did not end ok, so partial model text is not shown.
                request.stage_answer = text if status == "ok" else f"stopped: {status}"
                if status == "ok":
                    request.set(outcome="ok")
                else:
                    request.set(outcome="error", error=f"{status}: {detail}")
                return AgentResult(
                    status=status,
                    text=text,
                    turns=turns,
                    tool_calls=tool_calls,
                    usage=total_usage(),
                    cost_usd=total_cost(),
                    trace_id=request.trace_id,
                    detail=detail,
                    messages=messages,
                )

            while turns < cfg.max_turns:
                turns += 1
                response, call_cost = self._model_call(request, system, messages, tools)
                usage = usage + response.usage
                cost = cost + call_cost if cost is not None and call_cost is not None else None
                # The assistant turn goes back exactly as received (thinking blocks included).
                messages.append({"role": "assistant", "content": response.content})

                if response.stop_reason == "refusal":
                    why = response.refusal_category or "unspecified"
                    return finish("refusal", detail=f"the model declined (category: {why})")
                if response.stop_reason == "max_tokens":
                    return finish("max_tokens", detail="the response was cut off at max_tokens")
                if response.stop_reason == "end_turn":
                    # A finished answer is returned even if this turn crossed the budget:
                    # the money is spent, and the budget only stops the loop from continuing.
                    return finish("ok", text=response.text)
                if response.stop_reason != "tool_use" or not response.tool_calls:
                    return finish(
                        "error", detail=f"unexpected stop_reason {response.stop_reason!r}"
                    )
                if over := self._over_budget(total_usage(), total_cost()):
                    return finish("budget", detail=over)

                results = self._run_tools(response.tool_calls, request)
                tool_calls += len(results)
                messages.append({"role": "user", "content": _tool_result_blocks(results)})
                # Delegates may have spent a lot during that round: stop before the next call.
                if over := self._over_budget(total_usage(), total_cost()):
                    return finish("budget", detail=over)

            return finish("max_turns", detail=f"no final answer after {cfg.max_turns} turns")

    # --- internals ------------------------------------------------------------------------

    def _label(self, question: str) -> str:
        """Request name for the trace. Respects the privacy mode: no question text unless full."""
        if self.tracer.args_mode == "full":
            return question[:80]
        return f"ask:{args_hash({'question': question})}"

    def _model_call(
        self, request: Span, system: str, messages: list[dict[str, Any]], tools: list[dict]
    ) -> tuple[LLMResponse, Decimal | None]:
        with self.tracer.span(
            "model_call", self.config.name, self.llm.model, parent=request
        ) as span:
            response = self.llm.complete(system, messages, tools)
            span.set_usage(
                self.llm.model,
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
                cache_read_tokens=response.usage.cache_read_tokens,
                cache_write_tokens=response.usage.cache_write_tokens,
            )
            span.meta["stop_reason"] = response.stop_reason
            return response, span.cost_usd

    def _over_budget(self, usage: Usage, cost: Decimal | None) -> str | None:
        cfg = self.config
        if cfg.max_cost_usd is not None and cost is not None and cost > cfg.max_cost_usd:
            return f"cost ${cost} exceeded the ${cfg.max_cost_usd} budget"
        if cfg.max_total_tokens is not None and usage.total > cfg.max_total_tokens:
            return f"{usage.total:,} tokens exceeded the {cfg.max_total_tokens:,} token budget"
        return None

    def _run_tools(self, calls: list[ToolCall], request: Span) -> list[tuple[ToolCall, ToolResult]]:
        """Run every call from one assistant turn (concurrently when there are several)."""
        if len(calls) == 1:
            return [(calls[0], self._run_tool(calls[0], request))]
        workers = min(len(calls), self.config.max_parallel_tools)
        # Each worker runs in a copy of this context so tools see this request's spend tracker.
        contexts = [contextvars.copy_context() for _ in calls]
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="agent-tool") as pool:
            outcomes = list(
                pool.map(lambda ctx, c: ctx.run(self._run_tool, c, request), contexts, calls)
            )
        return list(zip(calls, outcomes, strict=True))  # order matches the model's request

    def _run_tool(self, call: ToolCall, request: Span) -> ToolResult:
        # parent= is explicit because worker threads do not inherit the current-span context.
        with self.tracer.span("tool_call", self.config.name, call.name, parent=request) as span:
            span.set_args(call.input)
            result = self.registry.execute(
                call.name, call.input, agent=self.config.name, gateway=self.gateway
            )
            if result.decision is not None:
                allowed = result.decision.allowed
                span.event(
                    "policy_decision",
                    "allow" if allowed else "deny",
                    outcome="ok" if allowed else "denied",
                    meta={"rule": result.decision.rule, "reason": result.decision.reason},
                )
            span.set(outcome=result.outcome, error=result.error)
            span.meta["result_chars"] = len(result.to_content())
            if result.truncated:
                span.meta["truncated"] = True
            return result


def _tool_result_blocks(results: list[tuple[ToolCall, ToolResult]]) -> list[dict[str, Any]]:
    """All results for one assistant turn go back together in a single user message."""
    blocks = []
    for call, result in results:
        block: dict[str, Any] = {
            "type": "tool_result",
            "tool_use_id": call.id,
            "content": result.to_content(),
        }
        if not result.ok:
            block["is_error"] = True
        blocks.append(block)
    return blocks
