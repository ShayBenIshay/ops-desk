import textwrap

import pytest
from pydantic import ValidationError

from opsdesk.config import load_config
from opsdesk.policy import AgentPolicy, Policy


def test_a_policy_parses_agents_and_rules():
    policy = Policy.model_validate(
        {
            "agents": {"main": {"max_risk": "propose", "tools": ["list_clients", "propose_x"]}},
            "rules": {"append-only": {"files": ["hours.yaml"]}},
        }
    )
    assert policy.agents["main"].max_risk == "propose"
    assert policy.agents["main"].tools == ["list_clients", "propose_x"]
    assert policy.rules["append-only"].files == ["hours.yaml"]


def test_rules_are_optional():
    policy = Policy.model_validate({"agents": {"main": {"max_risk": "read", "tools": ["a"]}}})
    assert policy.rules == {}


@pytest.mark.parametrize(
    "bad",
    [
        {"agents": {"main": {"max_risk": "root", "tools": ["a"]}}},  # unknown tier
        {"agents": {"main": {"max_risk": "read"}}},  # tools missing: no implicit "everything"
        {"agents": {"main": {"max_risk": "read", "tools": ["a", "a"]}}},  # duplicate
        {"agents": {"main": {"max_risk": "read", "tools": ["a"], "extra": 1}}},  # typo'd key
        {"agents": {"main": {"max_risk": "read", "tools": ["a"]}}, "rulez": {}},  # typo'd section
        {"agents": {"main": {"max_risk": "read", "tools": ["a"]}}, "rules": {"r": {}}},  # no files
        {"agents": {}},  # a policy that names no agent would deny everything silently
    ],
)
def test_invalid_policies_are_rejected(bad):
    with pytest.raises(ValidationError):
        Policy.model_validate(bad)


def test_read_only_default_covers_the_given_tools_at_the_read_tier():
    policy = Policy.read_only(agent="main", tools=["list_clients", "get_client"])
    assert policy.agents == {
        "main": AgentPolicy(max_risk="read", tools=["list_clients", "get_client"])
    }
    assert policy.rules == {}


def test_config_without_a_policy_section_has_no_policy(tmp_path):
    # The app turns "no policy" into the read-only default; config does not invent one.
    (tmp_path / "ops-desk.config.yaml").write_text(
        "data_dir: data\nself_entity: {slug: me, profile: me.md}\n", encoding="utf-8"
    )
    assert load_config(tmp_path / "ops-desk.config.yaml").policy is None


def test_the_acme_example_grants_propose_and_configures_the_house_rules(acme_config):
    assert acme_config.policy.agents["main"].max_risk == "propose"
    assert set(acme_config.policy.rules) == {
        "confirmed-payments-settled",
        "no-agent-receipts",
        "closed-tasks-append-only",
        "append-only",
        "leads-manual-close",
    }
    assert acme_config.proposals_dir.name == "proposals"
    assert acme_config.data_dir not in acme_config.proposals_dir.parents


def test_config_loads_a_policy_section(tmp_path):
    (tmp_path / "ops-desk.config.yaml").write_text(
        textwrap.dedent(
            """
            data_dir: data
            self_entity: {slug: me, profile: me.md}
            policy:
              agents:
                main: {max_risk: read, tools: [list_clients]}
            """
        ),
        encoding="utf-8",
    )
    config = load_config(tmp_path / "ops-desk.config.yaml")
    assert config.policy is not None
    assert config.policy.agents["main"].tools == ["list_clients"]
