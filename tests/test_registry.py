import json
import time

import pytest
from pydantic import BaseModel, ConfigDict

from opsdesk.gateway import AllowAll, Decision
from opsdesk.tools.registry import Tool, ToolError, ToolRegistry


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")
    n: int


def make_registry(handler, timeout_s=5.0, **kw) -> ToolRegistry:
    registry = ToolRegistry(**kw)
    registry.register(Tool("t", "a test tool", Args, "read", handler, timeout_s))
    return registry


def test_definitions_have_the_shape_the_api_expects():
    [d] = make_registry(lambda a: a.n).definitions()
    assert set(d) == {"name", "description", "input_schema"}
    schema = d["input_schema"]
    assert schema["type"] == "object" and "n" in schema["properties"]
    assert schema["additionalProperties"] is False
    assert "title" not in schema and "title" not in schema["properties"]["n"]


def test_definitions_can_be_filtered_to_an_allowlist():
    registry = make_registry(lambda a: a.n)
    assert registry.definitions(allowed=set()) == []
    assert [d["name"] for d in registry.definitions(allowed={"t"})] == ["t"]


def test_duplicate_registration_is_rejected():
    registry = make_registry(lambda a: a.n)
    with pytest.raises(ValueError):
        registry.register(Tool("t", "dup", Args, "read", lambda a: a.n))


def test_success():
    result = make_registry(lambda a: {"double": a.n * 2}).execute("t", {"n": 4})
    assert result.ok and result.data == {"double": 8}
    assert json.loads(result.to_content()) == {"ok": True, "data": {"double": 8}}
    assert result.latency_ms >= 0


def test_unknown_tool_is_an_error_result_listing_the_valid_names():
    result = make_registry(lambda a: 1).execute("nope", {})
    assert result.outcome == "error" and "Available: ['t']" in result.error


def test_bad_arguments_become_an_error_result_not_an_exception():
    registry = make_registry(lambda a: 1)
    missing = registry.execute("t", {})
    assert missing.outcome == "error" and "n:" in missing.error
    wrong_type = registry.execute("t", {"n": "lots"})
    assert wrong_type.outcome == "error"


def test_hallucinated_arguments_are_rejected():
    result = make_registry(lambda a: 1).execute("t", {"n": 1, "color": "red"})
    assert result.outcome == "error" and "color" in result.error


def test_tool_error_message_reaches_the_model():
    def handler(a):
        raise ToolError("client 'x' does not exist")

    result = make_registry(handler).execute("t", {"n": 1})
    assert result.outcome == "error" and result.error == "client 'x' does not exist"


def test_unexpected_exception_is_contained_and_not_leaked():
    def handler(a):
        raise RuntimeError("secret internal path /etc/passwd")

    result = make_registry(handler).execute("t", {"n": 1})
    assert result.outcome == "error"
    assert "RuntimeError" in result.error and "passwd" not in result.error


def test_timeout():
    def slow(a):
        time.sleep(0.5)

    result = make_registry(slow, timeout_s=0.05).execute("t", {"n": 1})
    assert result.outcome == "timeout" and "timed out" in result.error


def test_gateway_denial_prevents_the_handler_from_running():
    calls = []

    class DenyAll:
        def check(self, agent, tool, args):
            return Decision(False, "nope", rule="deny-all")

    registry = make_registry(lambda a: calls.append(a))
    result = registry.execute("t", {"n": 1}, gateway=DenyAll(), agent="finance")
    assert result.outcome == "denied" and "nope" in result.error
    assert result.decision.rule == "deny-all"
    assert calls == []


def test_gateway_sees_agent_tool_and_raw_args():
    seen = {}

    class Spy:
        def check(self, agent, tool, args):
            seen.update(agent=agent, tool=tool.name, args=args)
            return Decision(True, "ok")

    make_registry(lambda a: 1).execute("t", {"n": 3}, gateway=Spy(), agent="planner")
    assert seen == {"agent": "planner", "tool": "t", "args": {"n": 3}}


def test_allow_all_records_a_decision():
    result = make_registry(lambda a: 1).execute("t", {"n": 1}, gateway=AllowAll())
    assert result.ok and result.decision.allowed and result.decision.rule == "allow-all"


def test_list_results_are_truncated_and_say_so():
    registry = make_registry(
        lambda a: [{"i": i, "pad": "x" * 50} for i in range(500)], max_result_chars=2_000
    )
    result = registry.execute("t", {"n": 1})
    assert result.ok and result.truncated
    assert result.data["total"] == 500 and 0 < result.data["returned"] < 500
    content = result.to_content()
    assert len(content) < 2_200 and json.loads(content)["truncated"] is True


def test_dict_with_a_list_is_truncated_in_place():
    registry = make_registry(
        lambda a: {"summary": "kept", "rows": ["y" * 100] * 200}, max_result_chars=1_500
    )
    result = registry.execute("t", {"n": 1})
    assert result.truncated and result.data["summary"] == "kept"
    assert result.data["_truncated"]["total"] == 200


def test_small_results_are_untouched():
    result = make_registry(lambda a: [1, 2, 3]).execute("t", {"n": 1})
    assert result.data == [1, 2, 3] and not result.truncated
