from datetime import date
from pathlib import Path

import pytest

from opsdesk.adapters.yaml_kb import YamlKb
from opsdesk.agent.loop import Agent, AgentConfig
from opsdesk.agent.testing import ScriptedLLM
from opsdesk.config import load_config
from opsdesk.tools.builtin import build_tools
from opsdesk.tools.registry import ToolRegistry
from opsdesk.tracing import MemorySink, Tracer

ACME_CONFIG = Path(__file__).parent.parent / "examples" / "acme-agency" / "ops-desk.config.yaml"


@pytest.fixture(scope="session")
def acme_config():
    return load_config(ACME_CONFIG)


@pytest.fixture()
def kb(acme_config) -> YamlKb:
    return YamlKb.from_config(acme_config)


@pytest.fixture()
def agent_registry(kb) -> ToolRegistry:
    registry = ToolRegistry()
    for tool in build_tools(kb):
        registry.register(tool)
    return registry


@pytest.fixture()
def trace_sink() -> MemorySink:
    return MemorySink()


@pytest.fixture()
def make_agent(agent_registry, trace_sink):
    """Build an Agent on the Acme data with a scripted model and an in-memory trace."""

    def _make(responses, *, gateway=None, args_mode="hash", model="claude-sonnet-5-5", **cfg):
        llm = ScriptedLLM(responses, model=model)
        agent = Agent(
            llm,
            agent_registry,
            Tracer(trace_sink, args_mode=args_mode),
            business_name="Acme Agency",
            self_slug="acme-internal",
            gateway=gateway,
            config=AgentConfig(**cfg),
            today=date(2026, 11, 5),
        )
        return agent, llm

    return _make
