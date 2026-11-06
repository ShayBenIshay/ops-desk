"""Tool spec, registry, and the execution envelope.

The contract with the model: a tool call never raises. It always comes back as a ToolResult,
and a failure is a readable message the model can react to (fix its arguments, report the
problem, try something else).
"""

from __future__ import annotations

import contextvars
import json
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from opsdesk.gateway import Decision, Gateway
from opsdesk.policy import Risk

Outcome = Literal["ok", "error", "denied", "timeout"]


class ToolError(Exception):
    """An expected failure whose message is safe and useful to show the model."""


@dataclass(frozen=True)
class Tool:
    name: str
    description: str  # written for the model: when to use it, what to watch out for
    input_model: type[BaseModel]
    risk: Risk
    handler: Callable[[Any], Any]
    timeout_s: float = 10.0


@dataclass
class ToolResult:
    outcome: Outcome
    data: Any = None
    error: str | None = None
    truncated: bool = False
    latency_ms: float = 0.0
    decision: Decision | None = None

    @property
    def ok(self) -> bool:
        return self.outcome == "ok"

    def to_content(self) -> str:
        """The string sent back to the model as the tool_result content."""
        if self.ok:
            body: dict[str, Any] = {"ok": True, "data": self.data}
            if self.truncated:
                body["truncated"] = True
        else:
            body = {"ok": False, "error": self.error}
        return _dumps(body)


def _dumps(value: Any) -> str:
    # default=str renders Decimal and date as strings; money is never serialised as a float.
    return json.dumps(value, default=str, ensure_ascii=False)


def _strip_titles(schema: Any, in_properties: bool = False) -> Any:
    """Drop pydantic's auto-generated "title" noise to save tokens on every request."""
    if isinstance(schema, dict):
        return {
            k: _strip_titles(v, in_properties=(k == "properties"))
            for k, v in schema.items()
            if in_properties or k != "title"
        }
    if isinstance(schema, list):
        return [_strip_titles(v) for v in schema]
    return schema


class ToolRegistry:
    def __init__(self, max_result_chars: int = 20_000, max_workers: int = 8):
        self._tools: dict[str, Tool] = {}
        self.max_result_chars = max_result_chars
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="tool")

    # --- registration and schema export ------------------------------------------------------

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"tool '{tool.name}' is already registered")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def definitions(self, allowed: set[str] | None = None) -> list[dict[str, Any]]:
        """Tool definitions in the shape the Messages API expects."""
        return [
            {
                "name": t.name,
                "description": t.description,
                "input_schema": _strip_titles(t.input_model.model_json_schema()),
            }
            for t in self._tools.values()
            if allowed is None or t.name in allowed
        ]

    # --- execution ---------------------------------------------------------------------------

    def execute(
        self,
        name: str,
        raw_args: dict[str, Any] | None,
        *,
        agent: str = "main",
        gateway: Gateway | None = None,
    ) -> ToolResult:
        start = time.perf_counter()

        def result(outcome: Outcome, **kw: Any) -> ToolResult:
            return ToolResult(
                outcome=outcome, latency_ms=(time.perf_counter() - start) * 1000, **kw
            )

        tool = self._tools.get(name)
        if tool is None:
            return result("error", error=f"Unknown tool '{name}'. Available: {self.names()}")

        decision = None
        if gateway is not None:
            decision = gateway.check(agent, tool, dict(raw_args or {}))
            if not decision.allowed:
                return result(
                    "denied", error=f"Denied by policy: {decision.reason}", decision=decision
                )

        try:
            args = tool.input_model.model_validate(raw_args or {})
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or 'arguments'}: {e['msg']}"
                for e in exc.errors()
            )
            return result(
                "error", error=f"Invalid arguments for '{name}': {problems}", decision=decision
            )

        # The handler runs on a pool thread; copying the context lets it see the caller's current
        # trace span (and per-request spend), which is how a delegated agent nests under its caller.
        future = self._pool.submit(contextvars.copy_context().run, tool.handler, args)
        try:
            data = future.result(timeout=tool.timeout_s)
        except FutureTimeout:
            # The worker thread cannot be killed; fine for read-only tools, and the caller moves on.
            return result(
                "timeout",
                error=f"Tool '{name}' timed out after {tool.timeout_s}s",
                decision=decision,
            )
        except ToolError as exc:
            return result("error", error=str(exc), decision=decision)
        except Exception as exc:  # noqa: BLE001 - boundary: a tool must never crash the loop
            return result(
                "error",
                error=f"Internal error in tool '{name}' ({type(exc).__name__}).",
                decision=decision,
            )

        data, truncated = self._fit(data)
        return result("ok", data=data, truncated=truncated, decision=decision)

    # --- size cap ----------------------------------------------------------------------------

    def _fit(self, data: Any) -> tuple[Any, bool]:
        limit = self.max_result_chars
        if len(_dumps(data)) <= limit:
            return data, False
        if isinstance(data, list):
            kept = _largest_prefix(data, lambda items: items, limit)
            return {"items": kept, "returned": len(kept), "total": len(data)}, True
        if isinstance(data, dict):
            for key, value in data.items():
                if isinstance(value, list):

                    def build(items: list, key: str = key) -> dict:
                        return {**data, key: items}

                    kept = _largest_prefix(value, build, limit)
                    return {
                        **data,
                        key: kept,
                        "_truncated": {"key": key, "returned": len(kept), "total": len(value)},
                    }, True
        return {"note": "result too large and was cut off", "preview": _dumps(data)[:limit]}, True


def _largest_prefix(items: list, build: Callable[[list], Any], limit: int) -> list:
    """Longest prefix of ``items`` whose serialised form (via ``build``) fits within ``limit``."""
    lo, hi = 0, len(items)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(_dumps(build(items[:mid]))) <= limit:
            lo = mid
        else:
            hi = mid - 1
    return items[:lo]
