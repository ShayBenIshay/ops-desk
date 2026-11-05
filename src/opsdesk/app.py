"""Wiring: turn a deployment config into a ready-to-run Agent."""

from __future__ import annotations

from opsdesk.adapters.yaml_kb import YamlKb
from opsdesk.agent.llm import LLM, AnthropicLLM
from opsdesk.agent.loop import Agent, AgentConfig
from opsdesk.config import Config
from opsdesk.gateway import AllowAll, Gateway
from opsdesk.tools.builtin import build_tools
from opsdesk.tools.registry import ToolRegistry
from opsdesk.tracing import JsonlSink, PriceTable, Tracer


def make_llm(config: Config) -> LLM:
    return AnthropicLLM(model=config.agent.model, effort=config.agent.effort)


def build_agent(config: Config, llm: LLM | None = None, gateway: Gateway | None = None) -> Agent:
    kb = YamlKb.from_config(config)
    registry = ToolRegistry()
    for tool in build_tools(kb):
        registry.register(tool)
    tracer = Tracer(
        JsonlSink(config.trace.dir),
        args_mode=config.trace.args,
        prices=PriceTable.load(config.pricing_file),
    )
    return Agent(
        llm or make_llm(config),
        registry,
        tracer,
        business_name=kb.self_profile().name,
        self_slug=kb.self_slug,
        gateway=gateway or AllowAll(),  # AllowAll still records a policy decision per call
        config=AgentConfig(
            max_turns=config.agent.max_turns, max_cost_usd=config.agent.max_cost_usd
        ),
    )
