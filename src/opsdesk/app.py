"""Wiring: turn a deployment config into a ready-to-run Agent."""

from __future__ import annotations

from opsdesk.adapters.yaml_kb import YamlKb
from opsdesk.agent.llm import LLM, AnthropicLLM
from opsdesk.agent.loop import Agent, AgentConfig
from opsdesk.config import Config
from opsdesk.gateway import Gateway, PolicyGateway
from opsdesk.policy import Policy
from opsdesk.proposals import ProposalService, ProposalStore
from opsdesk.rules import AGENT_ONLY_RULES, RULES
from opsdesk.tools.builtin import build_tools
from opsdesk.tools.propose import PAYMENTS_FILE, TASKS_FILE, build_propose_tools
from opsdesk.tools.registry import ToolRegistry
from opsdesk.tracing import JsonlSink, PriceTable, Tracer

AGENT_NAME = "main"  # the single agent until phase 3 adds specialists


def make_llm(config: Config) -> LLM:
    return AnthropicLLM(model=config.agent.model, effort=config.agent.effort)


def build_registry(config: Config, kb: YamlKb) -> ToolRegistry:
    """Every tool the engine has (read and propose). What an agent may call is the policy's job."""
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


def build_agent(config: Config, llm: LLM | None = None, gateway: Gateway | None = None) -> Agent:
    kb = YamlKb.from_config(config)
    registry = build_registry(config, kb)
    tracer = Tracer(
        JsonlSink(config.trace.dir),
        args_mode=config.trace.args,
        prices=PriceTable.load(config.pricing_file),
    )
    policy = resolve_policy(config, registry)
    return Agent(
        llm or make_llm(config),
        registry,
        tracer,
        business_name=kb.self_profile().name,
        self_slug=kb.self_slug,
        gateway=gateway or PolicyGateway(policy),
        config=AgentConfig(
            name=AGENT_NAME,
            max_turns=config.agent.max_turns,
            max_cost_usd=config.agent.max_cost_usd,
            # The model is only shown what it may call; the gateway still enforces at execute.
            allowed_tools=set(policy.agents[AGENT_NAME].tools),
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


def resolve_policy(config: Config, registry: ToolRegistry) -> Policy:
    """The deployment's policy, or the read-only default when it configures none (fail closed)."""
    if config.policy is None:
        read_tools = [n for n in registry.names() if registry.get(n).risk == "read"]
        return Policy.read_only(AGENT_NAME, read_tools)
    unknown = sorted(
        {t for a in config.policy.agents.values() for t in a.tools} - set(registry.names())
    )
    if unknown:  # a typo in an allowlist would otherwise be a silent permanent denial
        raise ValueError(f"policy allows tools that are not registered: {unknown}")
    unknown_rules = sorted(set(config.policy.rules) - set(RULES))
    if unknown_rules:  # a misspelt rule would silently guard nothing
        raise ValueError(f"policy configures unknown rules: {unknown_rules}")
    if AGENT_NAME not in config.policy.agents:
        raise ValueError(f"policy has no entry for the agent '{AGENT_NAME}'")
    return config.policy
