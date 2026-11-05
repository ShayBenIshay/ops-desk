import pytest

from opsdesk.app import build_agent, resolve_policy
from opsdesk.policy import Policy
from opsdesk.tools.registry import ToolRegistry


def registry_with(kb):
    from opsdesk.tools.builtin import build_tools

    registry = ToolRegistry()
    for t in build_tools(kb):
        registry.register(t)
    return registry


def no_policy(acme_config, tmp_path):
    return acme_config.model_copy(
        update={
            "policy": None,
            "proposals_dir": tmp_path / "proposals",
            "trace": acme_config.trace.model_copy(update={"dir": tmp_path / "traces"}),
        }
    )


def test_no_policy_means_read_only_and_hides_the_propose_tools(acme_config, tmp_path):
    from opsdesk.agent.testing import ScriptedLLM, text_response

    agent = build_agent(no_policy(acme_config, tmp_path), llm=ScriptedLLM([text_response("x")]))
    registry = agent.registry
    read_tools = {n for n in registry.names() if registry.get(n).risk == "read"}
    propose_tools = {n for n in registry.names() if registry.get(n).risk == "propose"}
    assert propose_tools == {
        "propose_task_update",
        "propose_task_updates",
        "propose_payment_correction",
    }
    assert agent.config.allowed_tools == read_tools
    for name in propose_tools:
        result = registry.execute(name, {}, agent="main", gateway=agent.gateway)
        assert result.outcome == "denied"


def test_a_policy_naming_an_unregistered_tool_is_a_config_error(acme_config, kb):
    config = acme_config.model_copy(
        update={"policy": Policy.read_only("main", ["list_clients", "lst_clients"])}
    )
    with pytest.raises(ValueError, match="lst_clients"):
        resolve_policy(config, registry_with(kb))


def test_a_policy_configuring_an_unknown_rule_is_a_config_error(acme_config, kb):
    policy = Policy.model_validate(
        {
            "agents": {"main": {"max_risk": "read", "tools": ["list_clients"]}},
            "rules": {"apend-only": {"files": ["hours.yaml"]}},
        }
    )
    with pytest.raises(ValueError, match="apend-only"):
        resolve_policy(acme_config.model_copy(update={"policy": policy}), registry_with(kb))


def test_a_policy_without_the_main_agent_is_a_config_error(acme_config, kb):
    config = acme_config.model_copy(update={"policy": Policy.read_only("other", ["list_clients"])})
    with pytest.raises(ValueError, match="main"):
        resolve_policy(config, registry_with(kb))


def test_build_agent_enforces_the_acme_policy(acme_config, tmp_path):
    from opsdesk.agent.testing import ScriptedLLM, text_response

    config = acme_config.model_copy(
        update={
            "proposals_dir": tmp_path / "proposals",
            "trace": acme_config.trace.model_copy(update={"dir": tmp_path / "traces"}),
        }
    )
    agent = build_agent(config, llm=ScriptedLLM([text_response("hi")]))
    assert agent.config.name == "main"
    assert agent.config.allowed_tools == set(config.policy.agents["main"].tools)
    result = agent.registry.execute("list_clients", {}, agent="main", gateway=agent.gateway)
    assert result.ok
    stranger = agent.registry.execute("list_clients", {}, agent="stranger", gateway=agent.gateway)
    assert stranger.outcome == "denied"
