"""The trace event schema: one JSON line per span (or instant event).

Spans are written when they END, so a parent line appears after its children; use
``parent_span_id`` and ``seq`` (start order) to rebuild the tree, never file order.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

Kind = Literal["request", "model_call", "tool_call", "policy_decision"]
Outcome = Literal["ok", "error", "denied", "timeout"]
ArgsMode = Literal["full", "hash", "none"]


class TraceEvent(BaseModel):
    model_config = ConfigDict(extra="ignore")

    trace_id: str
    span_id: str
    parent_span_id: str | None = None
    seq: int  # start order within the emitting process
    ts: str  # UTC start time, ISO-8601 with milliseconds
    kind: Kind
    agent: str
    name: str  # tool name, model id, or request label; for policy_decision: allow/deny
    latency_ms: float | None = None
    outcome: Outcome | None = None
    error: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    cost_usd: Decimal | None = None
    args_hash: str | None = None
    args: dict[str, Any] | None = None  # only with args mode "full"
    meta: dict[str, Any] = {}
