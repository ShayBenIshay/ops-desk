"""Deployment configuration: where the data is and what the business itself is called."""

from __future__ import annotations

from datetime import tzinfo
from decimal import Decimal
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from opsdesk.agent.llm import Effort
from opsdesk.agent.specialists import DESK, SPECIALISTS
from opsdesk.alerts import AlertsConfig
from opsdesk.policy import Policy
from opsdesk.timeutil import zone
from opsdesk.tracing.events import ArgsMode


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
    """Load a config file; relative paths are resolved against the config file's folder."""
    path = Path(path).resolve()
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    config = Config(**raw)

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
        }
    )
