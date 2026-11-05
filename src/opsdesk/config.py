"""Deployment configuration: where the data is and what the business itself is called."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import yaml
from pydantic import BaseModel

from opsdesk.agent.llm import Effort
from opsdesk.policy import Policy
from opsdesk.tracing.events import ArgsMode


class SelfEntityConfig(BaseModel):
    slug: str  # value used in client_ref/owner fields to mean "the business itself"
    profile: str  # filename (relative to data_dir) of the business's own profile note


class TraceConfig(BaseModel):
    dir: Path = Path("traces")
    # What tool arguments are written to the trace: "hash" (default, fingerprint only),
    # "full" (the arguments themselves), or "none".
    args: ArgsMode = "hash"


class AgentSettings(BaseModel):
    model: str = "claude-sonnet-5-5"
    effort: Effort = "medium"
    max_turns: int = 10
    max_cost_usd: Decimal | None = None  # per request; needs a price for the model


class Config(BaseModel):
    data_dir: Path
    self_entity: SelfEntityConfig
    agent: AgentSettings = AgentSettings()
    trace: TraceConfig = TraceConfig()
    # Where proposed diffs are filed. Must be outside data_dir: agents never write to the data.
    proposals_dir: Path = Path("proposals")
    pricing_file: Path | None = None  # overrides the price table shipped with the package
    # None means "not configured": the app falls back to the read-only default, never allow-all.
    policy: Policy | None = None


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
            "proposals_dir": resolve(config.proposals_dir),
            "pricing_file": resolve(config.pricing_file) if config.pricing_file else None,
        }
    )
