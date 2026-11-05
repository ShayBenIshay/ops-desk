import pytest
from pydantic import BaseModel, ConfigDict

from opsdesk.agent.testing import text_response, tool_response
from opsdesk.gateway import PolicyGateway
from opsdesk.policy import Policy
from opsdesk.tools.registry import Tool, ToolRegistry


class NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


def tool(name, risk, calls=None):
    def handler(_):
        if calls is not None:
            calls.append(name)
        return {"ran": name}

    return Tool(name, f"test tool {name}", NoArgs, risk, handler)


def policy(max_risk="propose", tools=("reader", "proposer"), agent="main"):
    return Policy.model_validate({"agents": {agent: {"max_risk": max_risk, "tools": list(tools)}}})


# --- decisions ---------------------------------------------------------------------------------


def test_a_listed_tool_within_the_ceiling_is_allowed():
    gate = PolicyGateway(policy())
    for t in (tool("reader", "read"), tool("proposer", "propose")):
        decision = gate.check("main", t, {})
        assert decision.allowed and decision.rule == "allow"


def test_an_unknown_agent_is_denied():
    decision = PolicyGateway(policy()).check("stranger", tool("reader", "read"), {})
    assert not decision.allowed and decision.rule == "unknown-agent"


def test_a_registered_tool_missing_from_the_allowlist_is_denied():
    decision = PolicyGateway(policy()).check("main", tool("secret", "read"), {})
    assert not decision.allowed and decision.rule == "tool-not-allowed"


def test_a_tool_above_the_agents_risk_ceiling_is_denied_even_when_listed():
    gate = PolicyGateway(policy(max_risk="read", tools=["proposer"]))
    decision = gate.check("main", tool("proposer", "propose"), {})
    assert not decision.allowed and decision.rule == "risk-above-ceiling"


@pytest.mark.parametrize("ceiling", ["read", "propose", "execute"])
def test_the_execute_tier_is_always_denied(ceiling):
    gate = PolicyGateway(policy(max_risk=ceiling, tools=["danger"]))
    decision = gate.check("main", tool("danger", "execute"), {})
    assert not decision.allowed and decision.rule == "execute-disabled"


def test_denial_reasons_name_the_agent_and_tool_but_never_argument_values():
    gate = PolicyGateway(policy())
    decision = gate.check("main", tool("secret", "read"), {"amount": "98765.43", "note": "zzz"})
    assert "secret" in decision.reason and "main" in decision.reason
    assert "98765" not in decision.reason and "zzz" not in decision.reason


# --- through the registry: enforcement happens at execute time ---------------------------------


def test_a_hidden_tool_called_by_name_is_denied_and_its_handler_never_runs():
    calls = []
    registry = ToolRegistry()
    registry.register(tool("reader", "read", calls))
    registry.register(tool("secret", "read", calls))
    gate = PolicyGateway(policy(tools=["reader"]))

    ok = registry.execute("reader", {}, agent="main", gateway=gate)
    denied = registry.execute("secret", {}, agent="main", gateway=gate)

    assert ok.ok and denied.outcome == "denied"
    assert calls == ["reader"]
    assert denied.decision is not None and denied.decision.rule == "tool-not-allowed"


def test_an_execute_tool_never_runs_even_if_the_policy_lists_it():
    calls = []
    registry = ToolRegistry()
    registry.register(tool("danger", "execute", calls))
    gate = PolicyGateway(policy(max_risk="execute", tools=["danger"]))
    result = registry.execute("danger", {}, agent="main", gateway=gate)
    assert result.outcome == "denied" and calls == []


# --- through the agent loop ---------------------------------------------------------------------


def test_the_loop_reports_a_policy_denial_and_traces_the_rule(make_agent, trace_sink):
    gate = PolicyGateway(Policy.read_only("main", ["list_clients"]))
    agent, llm = make_agent(
        [tool_response(("get_client", {"slug": "juniper-cafe"})), text_response("not allowed")],
        gateway=gate,
    )
    result = agent.run("tell me about juniper")
    assert result.status == "ok"
    [block] = llm.calls[1]["messages"][-1]["content"]
    assert block["is_error"] is True and "Denied by policy" in block["content"]
    [decision] = [e for e in trace_sink.events if e.kind == "policy_decision"]
    assert decision.outcome == "denied" and decision.meta["rule"] == "tool-not-allowed"
