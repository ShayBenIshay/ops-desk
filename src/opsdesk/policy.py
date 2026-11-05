"""Policy configuration: who may call what, and which change rules apply.

This module is pure data (no imports from the rest of the package) so the gateway, the registry
and the config loader can all depend on it. Enforcement lives in ``gateway.py``.

A deployment that supplies no policy gets ``Policy.read_only``: fail closed, not allow-all.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Risk = Literal["read", "propose", "execute"]

# Lowest to highest. A tool is within an agent's ceiling when its rank is not above the ceiling's.
RISK_ORDER: tuple[Risk, ...] = ("read", "propose", "execute")


def risk_rank(risk: Risk) -> int:
    return RISK_ORDER.index(risk)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a mistyped key is an error, not a silent no-op


class AgentPolicy(_Strict):
    max_risk: Risk
    # Explicit list, no wildcard: an allowlist that can mean "everything" is not an allowlist.
    tools: list[str]

    @field_validator("tools")
    @classmethod
    def _no_duplicates(cls, tools: list[str]) -> list[str]:
        if len(set(tools)) != len(tools):
            raise ValueError("tools must not repeat a name")
        return tools


class RuleConfig(_Strict):
    files: list[str] = Field(min_length=1)  # data files (relative to data_dir) the rule guards


class Policy(_Strict):
    agents: dict[str, AgentPolicy] = Field(min_length=1)
    rules: dict[str, RuleConfig] = {}

    @classmethod
    def read_only(cls, agent: str, tools: list[str]) -> Policy:
        """The default when a deployment configures nothing: one agent, read tier only."""
        return cls(agents={agent: AgentPolicy(max_risk="read", tools=list(tools))})
