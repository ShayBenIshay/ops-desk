"""Deployment configuration: where the data is and what the business itself is called."""

from __future__ import annotations

import re
from datetime import tzinfo
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from opsdesk.agent.llm import Effort
from opsdesk.agent.specialists import DESK, SPECIALISTS
from opsdesk.alerts import AlertsConfig
from opsdesk.policy import Policy
from opsdesk.timeutil import zone
from opsdesk.tracing.events import ArgsMode

# What a preset (`extends:`) may hold: the setup a kind of deployment shares. Paths, the business's
# own slug and its time zone belong to each deployment and are refused in a preset.
PRESET_KEYS = frozenset({"agent", "agents", "policy", "alerts", "stage"})


class ConfigError(ValueError):
    """A config file that cannot be loaded as written. The message names the key and the reason."""


class SelfEntityConfig(BaseModel):
    slug: str  # value used in client_ref/owner fields to mean "the business itself"
    profile: str  # filename (relative to data_dir) of the business's own profile note


class TraceConfig(BaseModel):
    dir: Path = Path("traces")
    # What tool arguments are written to the trace: "hash" (default, fingerprint only),
    # "full" (the arguments themselves), or "none".
    args: ArgsMode = "hash"
    # Write live stage events next to the traces (<dir>/live/) so the stage can be watched while a
    # run happens. They hold only agent/tool/rule names, ids, times and numbers; no record text.
    live: bool = True


class StageConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Show record text (questions, answers, names, amounts) on the stage and in Telegram.
    # One switch for both. On by default: this is the owner's own back office. Turn it off
    # for a product or a client who must not see their data on screen.
    text: bool = True


# The record sources doctor checks for unmodeled fields, by loader name. The adapter's own table
# (YamlKb.unmodeled_fields) uses the same names; a test keeps the two in step.
DOCTOR_SOURCES = (
    "clients",
    "self_profile",
    "engagements",
    "payments",
    "tasks",
    "hours",
    "reminders",
    "leads",
)
# What a field name looks like. doctor prints a key only if it matches; anything else is counted.
FIELD_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
# A DNS name with at least one dot and no port, as a browser sends it in the Host header.
HOST_NAME = re.compile(r"(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{1,63}")


class DoctorConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Fields the data carries that the engine does not model, reviewed and safe to ignore, per
    # source (DOCTOR_SOURCES). doctor lists them instead of warning, so a new one stands out.
    # Deployment-only: real field names can name the owner's other tools, so never in a preset.
    known_unmodeled: dict[str, list[str]] = {}

    @field_validator("known_unmodeled")
    @classmethod
    def _check_known(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        unknown = sorted(set(value) - set(DOCTOR_SOURCES))
        if unknown:
            raise ValueError(f"unknown sources {unknown}; known: {list(DOCTOR_SOURCES)}")
        for source, names in value.items():
            bad = sum(1 for n in names if not FIELD_NAME.fullmatch(n))
            if bad:
                raise ValueError(f"{source}: {bad} name(s) that are not lowercase field names")
        return value


class WebConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Ask the desk from the dashboard (POST /ask). Off by default: it spends money and it is the
    # dashboard's one route that acts. It needs the API key in the server's environment.
    ask: bool = False
    # Checked before each question against everything spent today (terminal included), from the
    # traces, so a restart does not reset it. Deployment-only: never set in a preset.
    ask_daily_max_usd: Decimal = Field(Decimal("2.00"), gt=0)
    # Host names another device reaches this dashboard on, through a local HTTPS proxy such as
    # Tailscale serve (for example "box.tailnet-name.ts.net"). Every page there needs a login.
    remote_hosts: list[str] = []
    # Pages for a browser on this machine without a login. A server turns it off.
    allow_local: bool = True
    # The accounts and the session key, both written by `opsdesk web add-user`; relative paths
    # are resolved against the config's folder. Both must be readable by their owner only.
    users_file: Path = Path("web-users.json")
    secret_file: Path = Path("web-secret")
    # A login lasts this many days from the moment it was made, then it is asked for again.
    session_days: int = Field(7, ge=1, le=90)

    @field_validator("remote_hosts")
    @classmethod
    def _check_hosts(cls, value: list[str]) -> list[str]:
        hosts = [h.strip().lower() for h in value]
        for host in hosts:
            if host in ("localhost", "127.0.0.1", "[::1]", "::1") or not HOST_NAME.fullmatch(host):
                raise ValueError("remote_hosts holds a name that is not a plain remote host name")
        return hosts

    @model_validator(mode="after")
    def _something_can_reach_it(self) -> WebConfig:
        if not self.allow_local and not self.remote_hosts:
            raise ValueError(
                "allow_local is off and there are no remote_hosts: nothing could reach it"
            )
        return self


class AgentSettings(BaseModel):
    model: str = "claude-sonnet-5-5"
    effort: Effort = "medium"
    max_turns: int = 10
    max_cost_usd: Decimal | None = None  # per request; needs a price for the model


class Config(BaseModel):
    data_dir: Path
    self_entity: SelfEntityConfig
    # One agent that answers everything (phases 1-2), configured here...
    agent: AgentSettings = AgentSettings()
    # ...or a desk that delegates to specialists (phase 3). Keys are "desk" plus one or more of
    # the engine's specialists; each has its own model and budget. When set, `agent` is unused.
    agents: dict[str, AgentSettings] | None = None
    # IANA zone for showing times and for where a "day" starts (alerts, dashboard). Stored
    # timestamps stay UTC. The engine default is UTC; a deployment sets its own.
    timezone: str = "UTC"
    trace: TraceConfig = TraceConfig()
    alerts: AlertsConfig = AlertsConfig()
    stage: StageConfig = StageConfig()
    # Where proposed diffs are filed. Must be outside data_dir: agents never write to the data.
    proposals_dir: Path = Path("proposals")
    pricing_file: Path | None = None  # overrides the price table shipped with the package
    # None means "not configured": the app falls back to the read-only default, never allow-all.
    policy: Policy | None = None
    # The preset file this config extends, resolved by load_config; None when it extends none.
    extends: Path | None = None
    doctor: DoctorConfig = DoctorConfig()
    web: WebConfig = WebConfig()

    @field_validator("timezone")
    @classmethod
    def _check_timezone(cls, value: str) -> str:
        zone(value)  # raises ValueError("unknown time zone"), reported against this field
        return value

    @property
    def tz(self) -> tzinfo:
        return zone(self.timezone)

    @model_validator(mode="after")
    def _check_agents(self) -> Config:
        if self.agents is None:
            return self
        unknown = sorted(set(self.agents) - {DESK} - set(SPECIALISTS))
        if unknown:
            raise ValueError(f"agents has unknown names {unknown}; known: {_known()}")
        if DESK not in self.agents:
            raise ValueError(f"agents needs a '{DESK}' entry")
        if len(self.agents) < 2:
            raise ValueError("agents needs at least one specialist besides the desk")
        return self


def _known() -> list[str]:
    return [DESK, *SPECIALISTS]


def load_config(path: Path | str) -> Config:
    """Load a config file; relative paths are resolved against the config file's folder.

    With ``extends: <preset file>`` the preset's keys come first and each top-level key the config
    sets replaces the preset's whole, so a policy is never half one file and half the other.
    """
    path = Path(path).resolve()
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    preset_path = None
    if isinstance(raw, dict) and "extends" in raw:
        preset_path = _preset_path(path, raw.pop("extends"))
        raw = {**_read_preset(preset_path), **raw}
    config = Config(**raw, extends=preset_path)

    def resolve(p: Path) -> Path:
        return p if p.is_absolute() else (path.parent / p).resolve()

    return config.model_copy(
        update={
            "data_dir": resolve(config.data_dir),
            "trace": config.trace.model_copy(update={"dir": resolve(config.trace.dir)}),
            "alerts": config.alerts.model_copy(
                update={"state_file": resolve(config.alerts.state_file)}
            ),
            "proposals_dir": resolve(config.proposals_dir),
            "pricing_file": resolve(config.pricing_file) if config.pricing_file else None,
            "web": config.web.model_copy(
                update={
                    "users_file": resolve(config.web.users_file),
                    "secret_file": resolve(config.web.secret_file),
                }
            ),
        }
    )


def _preset_path(config_path: Path, value: object) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("extends: must name a preset file (a path relative to this config)")
    preset = Path(value)
    return preset if preset.is_absolute() else (config_path.parent / preset).resolve()


def _read_preset(path: Path) -> dict[str, Any]:
    """A preset's keys, checked: it may hold only PRESET_KEYS and cannot extend another."""
    if not path.is_file():
        raise ConfigError(f"extends: preset file {path} not found")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ConfigError(f"extends: preset {path.name} must be a mapping of config keys")
    if "extends" in raw:
        raise ConfigError(f"extends: preset {path.name} cannot extend another preset")
    refused = sorted(set(raw) - PRESET_KEYS)
    if refused:
        raise ConfigError(
            f"extends: preset {path.name} may not set {refused}; a preset holds only "
            f"{sorted(PRESET_KEYS)}. Paths, the business's slug and the time zone belong in "
            "the deployment's own config"
        )
    if isinstance(raw.get("alerts"), dict) and "state_file" in raw["alerts"]:
        raise ConfigError(f"extends: preset {path.name} may not set alerts.state_file (a path)")
    return raw
