"""``ask_<specialist>`` tools: how the desk hands a question to a specialist agent.

Each tool runs a whole specialist ``Agent`` as its handler. The specialist has its own model, its
own allowlist and risk ceiling (the gateway sees it under its own name), and its own budget. Its
trace spans nest under the desk's tool_call span because the registry runs handlers in a copy of
the caller's context. Its spend is added to the desk's request so the desk's budget covers it.

The tool is ``read`` tier: asking is not a change. What the specialist may do is limited by its own
policy entry, not by the desk's.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from opsdesk.agent.loop import Agent
from opsdesk.agent.specialists import SPECIALISTS, ask_tool_name
from opsdesk.agent.spend import current_spend
from opsdesk.tools.registry import Tool, ToolError

# A specialist runs several model calls; the registry default of 10 s would cut it off mid-answer.
ASK_TIMEOUT_S = 180.0


class AskArgs(BaseModel):
    question: str = Field(
        min_length=1,
        max_length=2000,
        description="One self-contained question. The specialist cannot see the conversation.",
    )


def build_ask_tools(specialists: dict[str, Agent]) -> list[Tool]:
    return [_ask_tool(name, agent) for name, agent in specialists.items()]


def _ask_tool(name: str, agent: Agent) -> Tool:
    def handler(args: AskArgs) -> dict:
        spend = current_spend()  # read before running: the specialist opens its own request
        result = agent.run(args.question)
        if spend is not None:
            spend.add(result.usage, result.cost_usd)
        if result.status != "ok":
            # Names the reason, never the question or any data.
            raise ToolError(f"the {name} specialist could not answer ({result.status}).")
        return {"specialist": name, "answer": result.text}

    return Tool(
        ask_tool_name(name),
        SPECIALISTS[name].description,
        AskArgs,
        "read",
        handler,
        timeout_s=ASK_TIMEOUT_S,
    )
