"""Wiring: turn a deployment config into a ready-to-run Agent.

Two shapes, chosen by the config:

* ``agent:`` (no ``agents:``) builds one agent named ``main`` that answers everything.
* ``agents:`` builds a ``desk`` with no data tools of its own, plus the configured specialists.
  The desk reaches a specialist only through its ``ask_<name>`` tool.
"""

from __future__ import annotations

from collections.abc import Mapping

from opsdesk.adapters.yaml_kb import YamlKb
from opsdesk.agent.llm import LLM, AnthropicLLM
from opsdesk.agent.loop import Agent, AgentConfig
from opsdesk.agent.specialists import DESK, ask_tool_name
from opsdesk.config import AgentSettings, Config
from opsdesk.gateway import Gateway, PolicyGateway
from opsdesk.policy import AgentPolicy, Policy
from opsdesk.proposals import ProposalService, ProposalStore
from opsdesk.rules import AGENT_ONLY_RULES, RULES
from opsdesk.tools.builtin import build_tools
from opsdesk.tools.delegate import build_ask_tools
from opsdesk.tools.propose import (
    PAYMENTS_FILE,
    PROPOSE_TOOL_FILES,
    TASKS_FILE,
    build_propose_tools,
)
from opsdesk.tools.registry import ToolRegistry
from opsdesk.tracing import JsonlSink, PriceTable, Tracer
from opsdesk.tracing.stage_live import StageEmitter, live_dir, transcripts_dir

AGENT_NAME = "main"  # the agent of a single-agent config


def make_llm_for(settings: AgentSettings) -> LLM:
    return AnthropicLLM(model=settings.model, effort=settings.effort)


def make_llm(config: Config) -> LLM:
    return make_llm_for(config.agent)


def specialist_names(config: Config) -> list[str]:
    """The specialists a multi-agent config runs, in config order (empty for a single agent)."""
    return [n for n in (config.agents or {}) if n != DESK]


def agent_names(config: Config) -> list[str]:
    return [DESK, *specialist_names(config)] if config.agents else [AGENT_NAME]


def build_registry(config: Config, kb: YamlKb) -> ToolRegistry:
    """Every data tool the engine has (read and propose); the policy decides who may call which."""
    registry = ToolRegistry()
    for tool in build_tools(kb):
        registry.register(tool)
    # The service only needs the policy's rules; which tools are allowed is resolved below.
    service = ProposalService(
        config.data_dir,
        ProposalStore(config.proposals_dir),
        config.policy or Policy.read_only(AGENT_NAME, []),
        editable={TASKS_FILE, PAYMENTS_FILE},
    )
    for tool in build_propose_tools(kb, service):
        registry.register(tool)
    return registry


def _stage_observers(config: Config) -> list[StageEmitter]:
    """The live stage emitter, if either the live events or the text channel is switched on."""
    if not (config.trace.live or config.stage.text):
        return []
    return [
        StageEmitter(
            live_dir(config.trace.dir) if config.trace.live else None,
            transcripts_dir(config.trace.dir) if config.stage.text else None,
        )
    ]


def build_agent(
    config: Config,
    llm: LLM | None = None,
    gateway: Gateway | None = None,
    llms: Mapping[str, LLM] | None = None,
) -> Agent:
    """The agent a question is asked of: ``main``, or the ``desk`` of a multi-agent config.

    ``llm`` is the model for a single agent; ``llms`` maps agent name to model for a desk and its
    specialists. Anything not supplied is built from the config (tests supply scripted models).
    """
    kb = YamlKb.from_config(config)
    registry = build_registry(config, kb)
    tracer = Tracer(
        JsonlSink(config.trace.dir),
        args_mode=config.trace.args,
        prices=PriceTable.load(config.pricing_file),
        observers=_stage_observers(config),
    )
    if config.agents is None:
        policy = resolve_policy(config, registry)
        return _agent(
            AGENT_NAME,
            "assistant",
            config.agent,
            llm or make_llm(config),
            registry,
            tracer,
            kb,
            policy,
            gateway,
        )

    specialists = specialist_names(config)
    policy = resolve_policy(config, registry)
    llms = llms or {}

    def llm_for(name: str) -> LLM:
        return llms.get(name) or make_llm_for(config.agents[name])

    agents = {
        name: _agent(
            name, name, config.agents[name], llm_for(name), registry, tracer, kb, policy, gateway
        )
        for name in specialists
    }
    desk_registry = ToolRegistry()
    for tool in build_ask_tools(agents):
        desk_registry.register(tool)
    return _agent(
        DESK, DESK, config.agents[DESK], llm_for(DESK), desk_registry, tracer, kb, policy, gateway
    )


def _agent(
    name: str,
    role: str,
    settings: AgentSettings,
    llm: LLM,
    registry: ToolRegistry,
    tracer: Tracer,
    kb: YamlKb,
    policy: Policy,
    gateway: Gateway | None,
) -> Agent:
    return Agent(
        llm,
        registry,
        tracer,
        business_name=kb.self_profile().name,
        self_slug=kb.self_slug,
        gateway=gateway or PolicyGateway(policy),
        config=AgentConfig(
            name=name,
            role=role,
            max_turns=settings.max_turns,
            max_cost_usd=settings.max_cost_usd,
            # The model is only shown what it may call; the gateway still enforces at execute.
            allowed_tools=set(policy.agents[name].tools),
        ),
    )


def human_service(config: Config) -> ProposalService:
    """A proposal service for changes the *user* asks for through their own commands. It applies
    the deployment's rules except the agent-only ones (see ``AGENT_ONLY_RULES``)."""
    if config.policy is None:
        policy = Policy.read_only(AGENT_NAME, [])
    else:
        rules = {n: r for n, r in config.policy.rules.items() if n not in AGENT_ONLY_RULES}
        policy = config.policy.model_copy(update={"rules": rules})
    return ProposalService(
        config.data_dir,
        ProposalStore(config.proposals_dir),
        policy,
        editable={PAYMENTS_FILE},
    )


def delegate_tool_names(config: Config) -> set[str]:
    """The desk's ``ask_*`` tools: outside the data registry, but a policy may name them."""
    return {ask_tool_name(n) for n in specialist_names(config)}


def resolve_policy(config: Config, registry: ToolRegistry) -> Policy:
    """The deployment's policy checked against what the config runs, or the read-only default
    when it configures none (fail closed)."""
    extra_tools = delegate_tool_names(config)
    names = agent_names(config)
    known = set(registry.names()) | set(extra_tools)
    if config.policy is None:
        read_tools = [n for n in registry.names() if registry.get(n).risk == "read"]
        if config.agents is None:
            return Policy.read_only(AGENT_NAME, read_tools)
        agents = {n: AgentPolicy(max_risk="read", tools=list(read_tools)) for n in names}
        agents[DESK] = AgentPolicy(max_risk="read", tools=sorted(extra_tools))
        return Policy(agents=agents)

    policy = config.policy
    unknown = sorted({t for a in policy.agents.values() for t in a.tools} - known)
    if unknown:  # a typo in an allowlist would otherwise be a silent permanent denial
        raise ValueError(f"policy allows tools that are not registered: {unknown}")
    unknown_rules = sorted(set(policy.rules) - set(RULES))
    if unknown_rules:  # a misspelt rule would silently guard nothing
        raise ValueError(f"policy configures unknown rules: {unknown_rules}")
    for name in names:
        if name not in policy.agents:
            raise ValueError(f"policy has no entry for the agent '{name}'")
    if config.agents is not None:
        _check_desk_shape(policy, extra_tools)
        _check_one_writer_per_file(policy, names)
    return policy


def _check_desk_shape(policy: Policy, ask_tools: set[str]) -> None:
    desk = policy.agents[DESK]
    if desk.max_risk != "read":
        raise ValueError(f"the '{DESK}' may not exceed the read tier (it has no write tools)")
    stray = sorted(set(desk.tools) - set(ask_tools))
    if stray:
        raise ValueError(f"the '{DESK}' may only use the ask_* tools, not {stray}")
    for name, agent in policy.agents.items():
        if name != DESK and set(agent.tools) & set(ask_tools):
            raise ValueError(f"only the '{DESK}' may delegate: '{name}' lists an ask_* tool")


def _check_one_writer_per_file(policy: Policy, names: list[str]) -> None:
    """Two agents proposing to one file would collide (one pending proposal per file)."""
    writers: dict[str, set[str]] = {}
    for name in names:
        for tool in policy.agents[name].tools:
            if tool in PROPOSE_TOOL_FILES:
                writers.setdefault(PROPOSE_TOOL_FILES[tool], set()).add(name)
    for file, agents in sorted(writers.items()):
        if len(agents) > 1:
            raise ValueError(f"{file} may be proposed to by one agent only, not {sorted(agents)}")
