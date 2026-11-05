"""Policy gateway: the single checkpoint every tool call passes through.

``PolicyGateway`` enforces per-agent allowlists and risk tiers from the deployment's ``Policy``.
``AllowAll`` remains only as a test fixture.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from opsdesk.policy import Policy, risk_rank

if TYPE_CHECKING:
    from opsdesk.tools.registry import Tool


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    rule: str | None = None  # which policy rule decided, for the trace


class Gateway(Protocol):
    def check(self, agent: str, tool: Tool, args: dict[str, Any]) -> Decision: ...


class AllowAll:
    """Test fixture only. The app never falls back to this: no policy means read-only."""

    def check(self, agent: str, tool: Tool, args: dict[str, Any]) -> Decision:
        return Decision(allowed=True, reason="allow-all (no policy configured)", rule="allow-all")


class PolicyGateway:
    """Deny by default: a call passes only if the agent is known, the tool is on its allowlist,
    and the tool's risk tier is within the agent's ceiling. The execute tier is never allowed.

    Reasons name the agent, the tool and the rule, never argument values.
    """

    def __init__(self, policy: Policy) -> None:
        self.policy = policy

    def check(self, agent: str, tool: Tool, args: dict[str, Any]) -> Decision:
        agent_policy = self.policy.agents.get(agent)
        if agent_policy is None:
            return Decision(False, f"agent '{agent}' has no policy", rule="unknown-agent")
        if tool.name not in agent_policy.tools:
            return Decision(
                False,
                f"agent '{agent}' is not allowed to use tool '{tool.name}'",
                rule="tool-not-allowed",
            )
        if tool.risk == "execute":
            return Decision(
                False,
                f"tool '{tool.name}' is in the execute tier, which is disabled",
                rule="execute-disabled",
            )
        if risk_rank(tool.risk) > risk_rank(agent_policy.max_risk):
            return Decision(
                False,
                f"tool '{tool.name}' is '{tool.risk}' tier, above agent '{agent}' ceiling "
                f"'{agent_policy.max_risk}'",
                rule="risk-above-ceiling",
            )
        return Decision(True, f"tool '{tool.name}' is allowed for agent '{agent}'", rule="allow")
