"""Spans and the tracer.

    with tracer.span("request", agent="main", name="ask") as req:
        with tracer.span("model_call", "main", model) as call:   # parent found automatically
            call.set_usage(model, input_tokens=..., output_tokens=...)

Nesting is automatic within a thread (a ContextVar). Worker threads do not inherit it, so code that
fans out must pass ``parent=`` explicitly. Tracing must never break the request: a failing sink is
logged and swallowed.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import logging
import threading
import time
import uuid
from collections.abc import Sequence
from contextvars import ContextVar
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol

from opsdesk.tracing.cost import PriceTable
from opsdesk.tracing.events import ArgsMode, Kind, Outcome, TraceEvent
from opsdesk.tracing.sinks import Sink

log = logging.getLogger("opsdesk.tracing")
_current: ContextVar[Span | None] = ContextVar("opsdesk_current_span", default=None)


class SpanObserver(Protocol):
    """Hears about spans as they happen (the trace sink only hears when a span has ended).

    An observer only reads. Whatever it does or raises, the trace file and the run are unaffected.
    """

    def on_start(self, span: Span) -> None: ...

    def on_end(self, event: TraceEvent, span: Span | None = None) -> None: ...


def args_hash(args: dict[str, Any]) -> str:
    """Stable short fingerprint of tool arguments (key order does not matter)."""
    canonical = json.dumps(args, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class Span:
    def __init__(
        self,
        tracer: Tracer,
        kind: Kind,
        agent: str,
        name: str,
        parent: Span | None,
        stage_text: str | None = None,
    ) -> None:
        self._tracer = tracer
        self.kind = kind
        self.agent = agent
        self.name = name
        self.trace_id = parent.trace_id if parent else f"t_{uuid.uuid4().hex[:12]}"
        self.parent_span_id = parent.span_id if parent else None
        self.span_id = f"s_{uuid.uuid4().hex[:8]}"
        self.seq = tracer._next_seq()
        self.ts = _now()
        # Text for the stage's transcript: what a run was asked and what it answered. Held in
        # memory only and never written to the trace line.
        self.stage_text = stage_text
        self.stage_answer: str | None = None
        self.fields: dict[str, Any] = {}
        self.meta: dict[str, Any] = {}
        self._t0 = time.perf_counter()
        self._token: Any = None

    # --- recording ----------------------------------------------------------------------------

    def set(self, **fields: Any) -> Span:
        """Set event fields: outcome, error, and so on."""
        self.fields.update(fields)
        return self

    def set_args(self, args: dict[str, Any]) -> Span:
        """Record tool arguments according to the tracer's privacy mode."""
        mode = self._tracer.args_mode
        if mode != "none":
            self.fields["args_hash"] = args_hash(args)
        if mode == "full":
            self.fields["args"] = args
        return self

    def set_usage(
        self,
        model: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
    ) -> Span:
        """Record token usage and compute cost; an unpriced model leaves cost empty, not guessed."""
        self.fields.update(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_write_tokens=cache_write_tokens,
        )
        cost = self._tracer.prices.cost(
            model, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens
        )
        if cost is None:
            self.meta["cost"] = f"no price configured for model '{model}'"
        else:
            self.fields["cost_usd"] = cost
        return self

    @property
    def cost_usd(self) -> Decimal | None:
        """Cost recorded by set_usage, or None if unset or the model has no price."""
        return self.fields.get("cost_usd")

    def event(self, kind: Kind, name: str, **fields: Any) -> None:
        """Emit an instant child event (for example a policy decision)."""
        self._tracer.event(kind, self.agent, name, parent=self, **fields)

    # --- lifecycle ----------------------------------------------------------------------------

    def __enter__(self) -> Span:
        self._token = _current.set(self)
        self._tracer._notify_start(self)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        _current.reset(self._token)
        if exc is not None and "outcome" not in self.fields:
            self.fields["outcome"] = "error"
            self.fields["error"] = f"{exc_type.__name__}: {exc}"
        self.fields.setdefault("outcome", "ok")
        self._tracer._emit(
            TraceEvent(
                trace_id=self.trace_id,
                span_id=self.span_id,
                parent_span_id=self.parent_span_id,
                seq=self.seq,
                ts=self.ts,
                kind=self.kind,
                agent=self.agent,
                name=self.name,
                latency_ms=round((time.perf_counter() - self._t0) * 1000, 3),
                meta=self.meta,
                **self.fields,
            ),
            self,
        )
        return False  # never swallow the caller's exception


class Tracer:
    def __init__(
        self,
        sink: Sink,
        args_mode: ArgsMode = "hash",
        prices: PriceTable | None = None,
        observers: Sequence[SpanObserver] = (),
    ) -> None:
        self.sink = sink
        self.observers: list[SpanObserver] = list(observers)
        self.args_mode: ArgsMode = args_mode  # "hash" by default: safe unless opted out
        self.prices = prices if prices is not None else PriceTable.load()
        self._seq = itertools.count(1)
        self._seq_lock = threading.Lock()

    def _next_seq(self) -> int:
        with self._seq_lock:
            return next(self._seq)

    def span(
        self,
        kind: Kind,
        agent: str,
        name: str,
        parent: Span | None = None,
        stage_text: str | None = None,
    ) -> Span:
        return Span(
            self, kind, agent, name, parent if parent is not None else _current.get(), stage_text
        )

    def event(
        self,
        kind: Kind,
        agent: str,
        name: str,
        parent: Span | None = None,
        outcome: Outcome = "ok",
        **fields: Any,
    ) -> None:
        parent = parent if parent is not None else _current.get()
        self._emit(
            TraceEvent(
                trace_id=parent.trace_id if parent else f"t_{uuid.uuid4().hex[:12]}",
                span_id=f"s_{uuid.uuid4().hex[:8]}",
                parent_span_id=parent.span_id if parent else None,
                seq=self._next_seq(),
                ts=_now(),
                kind=kind,
                agent=agent,
                name=name,
                latency_ms=0.0,
                outcome=outcome,
                **fields,
            )
        )

    def _emit(self, event: TraceEvent, span: Span | None = None) -> None:
        try:
            self.sink.write(event)
        except Exception:  # noqa: BLE001 - observability must not take the app down with it
            log.warning("failed to write trace event %s", event.span_id, exc_info=True)
        self._notify_end(event, span)  # after the sink: a problem here can never lose a trace line

    def _notify_start(self, span: Span) -> None:
        for observer in self.observers:
            try:
                observer.on_start(span)
            except Exception:  # noqa: BLE001 - an observer must not take the run down with it
                log.warning("span observer failed on start of %s", span.span_id, exc_info=True)

    def _notify_end(self, event: TraceEvent, span: Span | None) -> None:
        for observer in self.observers:
            try:
                observer.on_end(event, span)
            except Exception:  # noqa: BLE001
                log.warning("span observer failed on end of %s", event.span_id, exc_info=True)
