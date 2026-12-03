"""The server deploy kit (deploy/): the example config loads against the read-only preset, and the
systemd unit keeps the dashboard on 127.0.0.1, as its own user, with the data read-only."""

import shutil
from pathlib import Path

from opsdesk.config import load_config

ROOT = Path(__file__).parent.parent
DEPLOY = ROOT / "deploy"


def test_the_example_server_config_loads_once_filled_in(tmp_path):
    # Lay out /opt/ops-desk as on the server: config/ beside app/presets/.
    (tmp_path / "app" / "presets").mkdir(parents=True)
    shutil.copy(ROOT / "presets" / "business-kb-desk-read.yaml", tmp_path / "app" / "presets")
    (tmp_path / "config").mkdir()
    text = (DEPLOY / "server.config.example.yaml").read_text(encoding="utf-8")
    filled = (
        text.replace("<the slug your KB uses for the business itself>", "acme-internal")
        .replace("<that profile's file, relative to data_dir>", "acme-internal.md")
        .replace("<IANA zone name, for example Europe/Berlin>", "Europe/Berlin")
        .replace("<machine>.<tailnet>.ts.net", "box.example.ts.net")
    )
    assert "<" not in filled.split("#")[0]
    cfg = tmp_path / "config" / "ops-desk.yaml"
    cfg.write_text(filled, encoding="utf-8")
    config = load_config(cfg)
    assert config.extends.name == "business-kb-desk-read.yaml"
    assert config.web.remote_hosts == ["box.example.ts.net"] and config.web.allow_local is False
    assert config.web.users_file == tmp_path / "config" / "web-users.json"
    assert all(a.max_risk == "read" for a in config.policy.agents.values())


def test_the_unit_runs_as_its_own_user_on_localhost_with_the_data_read_only():
    unit = (DEPLOY / "ops-desk.service").read_text(encoding="utf-8")
    assert "User=opsdesk" in unit and "--host 127.0.0.1" in unit
    assert "0.0.0.0" not in unit and "funnel" not in unit
    assert "ReadOnlyPaths=/var/lib/ops-desk/data" in unit
    assert "ProtectSystem=strict" in unit and "NoNewPrivileges=true" in unit


def test_the_guide_never_suggests_a_public_port():
    guide = (DEPLOY / "DEPLOY.md").read_text(encoding="utf-8")
    assert "tailscale serve" in guide and "Never use `tailscale funnel`" in guide
    assert "0.0.0.0" not in guide
