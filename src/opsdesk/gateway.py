"""Policy gateway: the single checkpoint every tool call passes through.

Phase 1 ships only ``AllowAll``. The seam exists now so phase 2 (per-agent allowlists, risk tiers,
human approval) is a new Gateway implementation, not a change to the loop or the registry.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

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
    def check(self, agent: str, tool: Tool, args: dict[str, Any]) -> Decision:
        return Decision(allowed=True, reason="allow-all (no policy configured)", rule="allow-all")
