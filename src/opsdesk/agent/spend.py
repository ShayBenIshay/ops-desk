"""What an agent's delegates spent during one request, so a caller's budget covers them too.

``Agent.run`` opens a ``Spend`` for the request and publishes it in a ContextVar. A delegating tool
(``ask_finance``) reads it, runs the specialist, and adds the specialist's result. Tool calls copy
the caller's context (see ``ToolRegistry.execute`` and ``Agent._run_tools``), so the handler finds
the right request's ``Spend`` even when several requests run at once.
"""

from __future__ import annotations

import threading
from contextvars import ContextVar
from decimal import Decimal

from opsdesk.agent.llm import Usage

_current: ContextVar[Spend | None] = ContextVar("opsdesk_current_spend", default=None)


class Spend:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.usage = Usage()
        self.cost: Decimal | None = Decimal(0)  # None once any delegate had no configured price

    def add(self, usage: Usage, cost: Decimal | None) -> None:
        with self._lock:
            self.usage = self.usage + usage
            self.cost = self.cost + cost if self.cost is not None and cost is not None else None


def current_spend() -> Spend | None:
    return _current.get()


def set_current_spend(spend: Spend | None):
    """Returns the token to hand to ``reset_current_spend``."""
    return _current.set(spend)


def reset_current_spend(token) -> None:
    _current.reset(token)
