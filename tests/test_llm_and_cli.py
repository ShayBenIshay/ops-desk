from types import SimpleNamespace

import anthropic
import pytest

from opsdesk import cli
from opsdesk.agent.llm import AnthropicLLM, Usage
from opsdesk.agent.testing import ScriptedLLM, text_response, tool_response
from opsdesk.tracing import read_events

# --- AnthropicLLM: the SDK boundary, tested against a fake client ---------------------------------


class FakeClient:
    def __init__(self, response):
        self.captured = None
        self.messages = SimpleNamespace(create=self._create)
        self._response = response

    def _create(self, **kwargs):
        self.captured = kwargs
        return self._response


def sdk_response(content, stop_reason="end_turn", usage=None, stop_details=None):
    usage = usage or SimpleNamespace(
        input_tokens=120,
        output_tokens=30,
        cache_read_input_tokens=None,
        cache_creation_input_tokens=None,
    )
    return SimpleNamespace(
        content=content, stop_reason=stop_reason, usage=usage, stop_details=stop_details
    )


def test_blocks_are_parsed_and_the_raw_content_is_kept_for_echoing():
    thinking = SimpleNamespace(type="thinking", thinking="", signature="sig")
    text = SimpleNamespace(type="text", text="Let me check.")
    use = SimpleNamespace(type="tool_use", id="toolu_1", name="list_clients", input={})
    client = FakeClient(sdk_response([thinking, text, use], stop_reason="tool_use"))
    response = AnthropicLLM(client=client).complete("sys", [], [])
    assert response.text == "Let me check."
    assert [(c.id, c.name, c.input) for c in response.tool_calls] == [
        ("toolu_1", "list_clients", {})
    ]
    assert response.content == [thinking, text, use]  # thinking block preserved, in order
    assert response.stop_reason == "tool_use"


def test_missing_cache_counters_become_zero():
    response = AnthropicLLM(client=FakeClient(sdk_response([]))).complete("s", [], [])
    assert response.usage == Usage(120, 30, 0, 0)


def test_cache_counters_are_read_when_present():
    usage = SimpleNamespace(
        input_tokens=10,
        output_tokens=5,
        cache_read_input_tokens=900,
        cache_creation_input_tokens=300,
    )
    response = AnthropicLLM(client=FakeClient(sdk_response([], usage=usage))).complete("s", [], [])
    assert response.usage == Usage(10, 5, 900, 300)


def test_refusal_details_are_lifted_out():
    details = SimpleNamespace(category="bio", explanation="declined")
    response = AnthropicLLM(
        client=FakeClient(sdk_response([], stop_reason="refusal", stop_details=details))
    ).complete("s", [], [])
    assert (response.refusal_category, response.refusal_explanation) == ("bio", "declined")


def test_request_parameters():
    client = FakeClient(sdk_response([]))
    tools = [{"name": "t", "description": "d", "input_schema": {"type": "object"}}]
    AnthropicLLM("claude-sonnet-5-5", effort="high", client=client).complete(
        "SYSTEM", [{"role": "user", "content": "hi"}], tools
    )
    sent = client.captured
    assert sent["model"] == "claude-sonnet-5-5" and sent["max_tokens"] == 16_000
    assert sent["system"] == "SYSTEM" and sent["tools"] == tools
    assert sent["output_config"] == {"effort": "high"}
    assert sent["cache_control"] == {"type": "ephemeral"}
    # No forced tool choice and no thinking override: both are rejected by this model family.
    assert "tool_choice" not in sent and "thinking" not in sent and "temperature" not in sent


def test_no_tools_means_no_tools_parameter_and_caching_can_be_off():
    client = FakeClient(sdk_response([]))
    AnthropicLLM(cache=False, client=client).complete("s", [], [])
    assert "tools" not in client.captured and "cache_control" not in client.captured


# --- CLI: opsdesk ask ----------------------------------------------------------------------------


@pytest.fixture()
def config_file(acme_config, tmp_path):
    path = tmp_path / "ops-desk.config.yaml"
    path.write_text(
        f"data_dir: {acme_config.data_dir.as_posix()}\n"
        "self_entity: {slug: acme-internal, profile: acme-internal.md}\n"
        f"trace: {{dir: {(tmp_path / 'traces').as_posix()}, args: hash}}\n",
        encoding="utf-8",
    )
    return path


def patch_llm(monkeypatch, responses):
    monkeypatch.setattr(cli, "make_llm", lambda config: ScriptedLLM(responses))


def test_ask_prints_the_answer_and_a_footer_and_records_a_trace(
    config_file, monkeypatch, capsys, tmp_path
):
    patch_llm(
        monkeypatch,
        [tool_response(("list_clients", {})), text_response("You have 6 clients.")],
    )
    code = cli.main(["ask", "--config", str(config_file), "how", "many", "clients?"])
    out, err = capsys.readouterr()
    assert code == 0 and out.strip() == "You have 6 clients."
    assert "[trace t_" in err and "2 turns, 1 tool calls" in err
    assert len(read_events(tmp_path / "traces")) == 5  # request, 2 model calls, tool, policy


def test_ask_trace_flag_prints_the_tree(config_file, monkeypatch, capsys):
    patch_llm(monkeypatch, [text_response("hi")])
    cli.main(["ask", "--config", str(config_file), "--trace", "hello"])
    assert "model_call claude-sonnet-5-5" in capsys.readouterr().err


def test_ask_reports_a_stopped_run_with_exit_code_2(config_file, monkeypatch, capsys):
    patch_llm(monkeypatch, [text_response("", stop_reason="max_tokens")])
    code = cli.main(["ask", "--config", str(config_file), "hello"])
    out, err = capsys.readouterr()
    assert code == 2 and out == "" and "stopped: max_tokens" in err


def test_ask_turns_sdk_errors_into_a_friendly_message(config_file, monkeypatch, capsys):
    def no_key(system, messages, tools):
        raise anthropic.AnthropicError("Could not resolve authentication method")

    patch_llm(monkeypatch, [no_key])
    code = cli.main(["ask", "--config", str(config_file), "hello"])
    err = capsys.readouterr().err
    assert code == 1 and "model call failed" in err and "ANTHROPIC_API_KEY" in err


def test_ask_handles_the_sdks_missing_credentials_typeerror(config_file, monkeypatch, capsys):
    # What the real SDK raises when no API key or profile exists (seen when running the CLI).
    def no_credentials(system, messages, tools):
        raise TypeError('"Could not resolve authentication method. Expected one of api_key..."')

    patch_llm(monkeypatch, [no_credentials])
    code = cli.main(["ask", "--config", str(config_file), "hello"])
    assert code == 1 and "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_ask_does_not_hide_unrelated_typeerrors(config_file, monkeypatch):
    def bug(system, messages, tools):
        raise TypeError("unsupported operand type(s)")

    patch_llm(monkeypatch, [bug])
    with pytest.raises(TypeError, match="unsupported operand"):
        cli.main(["ask", "--config", str(config_file), "hello"])


def test_ask_needs_a_config(monkeypatch, capsys):
    monkeypatch.delenv("OPSDESK_CONFIG", raising=False)
    assert cli.main(["ask", "hello"]) == 1
    assert "--config" in capsys.readouterr().err


def test_ask_model_override_reaches_the_llm_factory(config_file, monkeypatch):
    seen = {}

    def factory(config):
        seen["model"], seen["effort"] = config.agent.model, config.agent.effort
        return ScriptedLLM([text_response("hi")], model=config.agent.model)

    monkeypatch.setattr(cli, "make_llm", factory)
    cli.main(
        [
            "ask",
            "--config",
            str(config_file),
            "--model",
            "claude-haiku-4-5",
            "--effort",
            "low",
            "hello",
        ]
    )
    assert seen == {"model": "claude-haiku-4-5", "effort": "low"}
