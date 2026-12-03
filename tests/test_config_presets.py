"""`extends:` in a config: the shared setup (agents, policy) comes from a tracked preset, so a
deployment's own config holds only what is its own (paths, the business's slug, time zone)."""

import shutil
import textwrap
from pathlib import Path

import pytest

from opsdesk import cli
from opsdesk.config import ConfigError, load_config

ROOT = Path(__file__).parent.parent
PRESET = ROOT / "presets" / "business-kb-desk.yaml"
DESK_CONFIG = ROOT / "examples" / "acme-agency" / "ops-desk.desk.config.yaml"
OWN = "data_dir: data\nself_entity: {slug: me, profile: me.md}\n"
HOUSE_RULES = {
    "confirmed-payments-settled",
    "no-agent-receipts",
    "closed-tasks-append-only",
    "append-only",
    "leads-manual-close",
}


def write(path: Path, text: str) -> Path:
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


def test_a_config_takes_the_desk_setup_from_a_preset(tmp_path):
    config = load_config(write(tmp_path / "c.yaml", f"extends: {PRESET}\n{OWN}"))
    assert set(config.agents) == {"desk", "finance", "planner"}
    assert config.policy.agents["desk"].tools == ["ask_finance", "ask_planner"]
    assert set(config.policy.rules) == HOUSE_RULES
    assert config.extends == PRESET.resolve()
    assert config.data_dir == (tmp_path / "data").resolve()  # still the config's own


def test_the_preset_path_is_relative_to_the_config_file(tmp_path):
    (tmp_path / "presets").mkdir()
    shutil.copy(PRESET, tmp_path / "presets" / "desk.yaml")
    (tmp_path / "private").mkdir()
    cfg = write(tmp_path / "private" / "c.yaml", f"extends: ../presets/desk.yaml\n{OWN}")
    config = load_config(cfg)
    assert config.extends == (tmp_path / "presets" / "desk.yaml").resolve()
    assert config.data_dir == (tmp_path / "private" / "data").resolve()


def test_a_key_the_config_sets_replaces_the_preset_key_whole(tmp_path):
    own_policy = """\
        policy:
          agents:
            desk: {max_risk: read, tools: [ask_finance]}
            finance: {max_risk: read, tools: [list_clients]}
        """
    config = load_config(
        write(tmp_path / "c.yaml", f"extends: {PRESET}\n{OWN}" + textwrap.dedent(own_policy))
    )
    assert set(config.policy.agents) == {"desk", "finance"}  # the preset's planner is not kept
    assert config.policy.rules == {}  # nor are its rules: no half-merged policy
    assert set(config.agents) == {"desk", "finance", "planner"}  # keys not set still come through


@pytest.mark.parametrize(
    ("line", "fragment"),
    [
        ("data_dir: elsewhere", "data_dir"),
        ("proposals_dir: elsewhere", "proposals_dir"),
        ("trace: {dir: elsewhere}", "trace"),
        ("timezone: UTC", "timezone"),
        ("self_entity: {slug: x, profile: x.md}", "self_entity"),
        ("alerts: {state_file: sent.json}", "state_file"),
        ("extends: other.yaml", "cannot extend"),
        ("doctor: {known_unmodeled: {}}", "doctor"),  # real field names stay private
    ],
)
def test_a_preset_holds_only_the_shared_setup(tmp_path, line, fragment):
    write(tmp_path / "p.yaml", f"agents: {{desk: {{}}, finance: {{}}}}\n{line}\n")
    cfg = write(tmp_path / "c.yaml", f"extends: p.yaml\n{OWN}")
    with pytest.raises(ConfigError, match=fragment):
        load_config(cfg)


def test_a_missing_preset_is_an_error_not_a_fallback(tmp_path):
    cfg = write(tmp_path / "c.yaml", f"extends: nowhere.yaml\n{OWN}")
    with pytest.raises(ConfigError, match="extends.*nowhere.yaml.*not found"):
        load_config(cfg)


@pytest.mark.parametrize("text", ["- a\n- b\n", "", "just text\n"])
def test_a_preset_must_be_a_mapping(tmp_path, text):
    write(tmp_path / "p.yaml", text)
    cfg = write(tmp_path / "c.yaml", f"extends: p.yaml\n{OWN}")
    with pytest.raises(ConfigError, match="extends"):
        load_config(cfg)


@pytest.mark.parametrize("value", ["null", "[a, b]", "''"])
def test_extends_must_name_a_file(tmp_path, value):
    cfg = write(tmp_path / "c.yaml", f"extends: {value}\n{OWN}")
    with pytest.raises(ConfigError, match="extends"):
        load_config(cfg)


def test_the_cli_reports_a_preset_problem_in_one_line(tmp_path, capsys):
    cfg = write(tmp_path / "c.yaml", f"extends: nowhere.yaml\n{OWN}")
    assert cli.main(["doctor", "--config", str(cfg)]) == 1
    err = capsys.readouterr().err
    assert err.startswith("error: extends:") and "Traceback" not in err


def test_a_config_without_extends_has_no_preset(acme_config):
    assert acme_config.extends is None


def test_the_acme_desk_config_uses_the_shared_preset_and_keeps_its_setup():
    config = load_config(DESK_CONFIG)
    assert config.extends == PRESET.resolve()
    assert config.agents["desk"].model == "claude-haiku-4-5"
    assert config.agents["desk"].max_turns == 6
    assert config.agents["finance"].model == "claude-sonnet-5-5"
    assert config.agents["planner"].max_cost_usd is not None
    assert config.policy.agents["desk"].max_risk == "read"
    assert config.policy.agents["finance"].tools == [
        "list_clients",
        "get_client",
        "get_engagements",
        "list_payments",
        "compute_balance",
        "hours_summary",
        "propose_payment_correction",
    ]
    assert config.policy.agents["planner"].tools == [
        "list_clients",
        "get_client",
        "list_tasks",
        "list_reminders",
        "propose_task_update",
        "propose_task_updates",
    ]
    assert set(config.policy.rules) == HOUSE_RULES
    assert config.timezone == "Asia/Jerusalem"  # the deployment's own, not the preset's


# --- the read-only desk, for a server (no proposals until they become pull requests) ----------

READ_PRESET = ROOT / "presets" / "business-kb-desk-read.yaml"


def test_the_read_only_preset_is_the_same_desk_with_no_way_to_propose(tmp_path):
    import yaml

    from opsdesk.agent.testing import ScriptedLLM
    from opsdesk.app import build_agent

    desk = yaml.safe_load(PRESET.read_text(encoding="utf-8"))
    read = yaml.safe_load(READ_PRESET.read_text(encoding="utf-8"))
    assert read["agents"] == desk["agents"]  # one desk, two ways to run it: keep them in step
    acme = (ROOT / "examples" / "acme-agency" / "data").as_posix()
    own = f"data_dir: {acme}\nself_entity: {{slug: acme-internal, profile: acme-internal.md}}\n"
    config = load_config(write(tmp_path / "c.yaml", f"extends: {READ_PRESET}\n{own}"))
    for name, agent in config.policy.agents.items():
        assert agent.max_risk == "read", name
        assert not [t for t in agent.tools if t.startswith("propose_")], name
    for name in ("finance", "planner"):
        full = [t for t in desk["policy"]["agents"][name]["tools"] if not t.startswith("propose_")]
        assert config.policy.agents[name].tools == full  # every read tool is still there
    models = {n: ScriptedLLM([], model="claude-sonnet-5-5") for n in ("desk", "finance", "planner")}
    build_agent(config, llms=models)  # the engine's own policy checks accept it
