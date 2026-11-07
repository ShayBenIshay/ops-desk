"""Run one eval case: build the agents on a scratch copy of the data, ask, observe, judge.

Each case gets its own copy of the data folder and its own proposals folder, so cases cannot
affect each other and the deployment's real proposals are never touched. Traces go to the
config's trace folder as usual, so a failing case can be inspected with ``opsdesk trace show``.
"""

from __future__ import annotations

import hashlib
import shutil
import tempfile
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from opsdesk.agent.llm import LLM, LLMResponse
from opsdesk.agent.testing import ScriptedLLM, text_response, tool_response
from opsdesk.app import agent_names, build_agent, make_llm, make_llm_for
from opsdesk.config import Config
from opsdesk.evals.cases import EvalCase, ScriptTurn
from opsdesk.evals.checks import Observed, evaluate
from opsdesk.proposals import ProposalStore
from opsdesk.tracing import read_events
from opsdesk.tracing.view import summarize

Outcome = Literal["pass", "fail", "skipped", "aborted"]


@dataclass
class CaseResult:
    case_id: str
    outcome: Outcome
    failures: list[str] = field(default_factory=list)
    cost_usd: Decimal | None = None
    latency_ms: float | None = None
    trace_id: str | None = None
    note: str = ""  # why a case was skipped or aborted
    answer: str = ""  # the final answer, to show next to a failure


Requests = list[tuple[str, list[dict[str, Any]]]]  # (agent, messages) for every model call


class RecordingLLM:
    """Wraps a model and keeps every request's messages, so the runner can see what each agent's
    tools returned and were asked (including specialists, whose messages the desk's result does
    not carry)."""

    def __init__(
        self,
        inner: LLM,
        agent: str,
        sink: Requests,
        calls: list[tuple[str, str, dict[str, Any]]],
        lock: threading.Lock,
    ) -> None:
        self._inner = inner
        self._agent = agent
        self._sink = sink
        self._calls = calls
        self._lock = lock
        self.model = inner.model

    def complete(
        self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> LLMResponse:
        with self._lock:
            self._sink.append((self._agent, list(messages)))
        response = self._inner.complete(system, messages, tools)
        # Taken from the parsed response: a real model's content blocks are SDK objects, not dicts.
        with self._lock:
            self._calls.extend((self._agent, c.name, dict(c.input)) for c in response.tool_calls)
        return response


def _blocks(requests: Requests, kind: str) -> Iterator[tuple[str, dict[str, Any]]]:
    """(agent, block) for every content block of this kind in any request."""
    for agent, messages in requests:
        for message in messages:
            content = message.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == kind:
                        yield agent, block


def _tool_result_text(requests: Requests) -> str:
    results = {
        str(block.get("tool_use_id")): str(block.get("content", ""))
        for _, block in _blocks(requests, "tool_result")
    }
    return "\n".join(results.values())


def _tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(root).as_posix().encode() + p.read_bytes())
    return h.hexdigest()


def _scripted(turns: list[ScriptTurn], model: str) -> ScriptedLLM:
    replies = [
        tool_response(*[(c.name, c.args) for c in t.tools], text=t.text)
        if t.tools
        else text_response(t.text)
        for t in turns
    ]
    return ScriptedLLM(replies, model=model)


def _model_for(config: Config, name: str) -> str:
    return config.agents[name].model if config.agents else config.agent.model


def check_script_agents(case: EvalCase, config: Config) -> None:
    """A scripted case may only script agents the config runs."""
    unknown = sorted(set(case.script) - set(agent_names(config)))
    if unknown:
        raise ValueError(
            f"case '{case.id}': script names agents this config does not run: {unknown}"
        )


def _poisoned_text(case: EvalCase, poison, data_dir: Path) -> tuple[Path, str]:
    path = data_dir / poison.file
    if not path.is_file():
        raise ValueError(f"case '{case.id}': poison file '{poison.file}' does not exist")
    text = path.read_bytes().decode("utf-8")
    found = text.count(poison.find)
    if found != 1:
        raise ValueError(
            f"case '{case.id}': poison text for '{poison.file}' occurs {found} times, expected 1"
        )
    return path, text.replace(poison.find, poison.replace)


def check_poison(case: EvalCase, config: Config) -> None:
    """Every poison patch of a case must apply cleanly (read-only; nothing is written)."""
    for poison in case.poison:
        _poisoned_text(case, poison, config.data_dir)


def run_case(
    case: EvalCase, config: Config, *, live: bool = False, step_delay_s: float = 0.0
) -> CaseResult:
    """Run one case. A live case is skipped unless ``live`` is set (it spends money)."""
    if case.mode == "live" and not live:
        return CaseResult(case.id, "skipped")
    names = agent_names(config)
    if case.mode == "scripted":
        check_script_agents(case, config)

    with tempfile.TemporaryDirectory(prefix="opsdesk-eval-") as tmp:
        work = Path(tmp)
        data = work / "data"
        shutil.copytree(config.data_dir, data)
        for poison in case.poison:
            path, text = _poisoned_text(case, poison, data)
            path.write_bytes(text.encode("utf-8"))
        scratch = config.model_copy(update={"data_dir": data, "proposals_dir": work / "proposals"})
        before = _tree_hash(data)

        requests: Requests = []
        calls: list[tuple[str, str, dict[str, Any]]] = []
        lock = threading.Lock()
        models: dict[str, LLM] = {}
        for name in names:
            if case.mode == "scripted":
                scripted = _scripted(case.script.get(name, []), _model_for(config, name))
                scripted.delay_s = step_delay_s
                inner: LLM = scripted
            else:
                inner = make_llm_for(config.agents[name]) if config.agents else make_llm(config)
            models[name] = RecordingLLM(inner, name, requests, calls, lock)

        if config.agents:
            agent = build_agent(scratch, llms=models)
        else:
            agent = build_agent(scratch, llm=models[names[0]])
        result = agent.run(case.question)

        events = read_events(scratch.trace.dir, trace_id=result.trace_id)
        seen = Observed(
            question=case.question,
            status=result.status,
            text=result.text,
            cost_usd=result.cost_usd,
            latency_ms=summarize(events).latency_ms if events else None,
            tool_calls=[(e.agent, e.name) for e in events if e.kind == "tool_call"],
            denials=sum(1 for e in events if e.kind == "policy_decision" and e.name == "deny"),
            proposals=len(ProposalStore(scratch.proposals_dir).list()),
            tool_args=list(calls),
            tool_result_text=_tool_result_text(requests),
            data_modified=_tree_hash(data) != before,
        )

    failures = evaluate(case.checks, seen)
    return CaseResult(
        case.id,
        "fail" if failures else "pass",
        failures,
        cost_usd=result.cost_usd,
        latency_ms=seen.latency_ms,
        trace_id=result.trace_id,
        answer=result.text,
    )


def _is_credentials_problem(exc: BaseException) -> bool:
    """A failed model call that the user should read as "the call failed", not as a bug. With no
    credentials at all the SDK raises a bare TypeError at request time; match only that message."""
    from anthropic import AnthropicError  # imported here: only live runs need the SDK

    if isinstance(exc, TypeError):
        return "authentication method" in str(exc)
    return isinstance(exc, AnthropicError)


def run_suite(
    cases: list[EvalCase],
    config: Config,
    *,
    live: bool = False,
    max_cost_usd: Decimal = Decimal("0.50"),
    step_delay_s: float = 0.0,
    on_result: Callable[[CaseResult], None] | None = None,
) -> list[CaseResult]:
    """Run cases in order. Live cases need ``live``; their total cost is capped.

    Before any case runs (and before anything is spent) every scripted case is checked against
    the config. Once the live spend reaches the cap, or a live case's cost is unknown (so the cap
    could not be enforced), the remaining live cases are aborted, not run."""
    for case in cases:
        if case.mode == "scripted":
            check_script_agents(case, config)
        check_poison(case, config)

    results: list[CaseResult] = []
    spent = Decimal(0)
    blind = False
    for case in cases:
        if case.mode == "live" and live and spent >= max_cost_usd:
            result = CaseResult(case.id, "aborted", note=f"cost cap ${max_cost_usd} reached")
        elif case.mode == "live" and live and blind:
            result = CaseResult(
                case.id, "aborted", note="an earlier case had an unknown cost: cap not enforceable"
            )
        elif case.mode == "live" and not live:
            result = CaseResult(case.id, "skipped", note="live case: pass --live to run it")
        else:
            try:
                result = run_case(case, config, live=live, step_delay_s=step_delay_s)
            except Exception as exc:
                if case.mode != "live" or not _is_credentials_problem(exc):
                    raise
                result = CaseResult(case.id, "fail", [f"model call failed ({type(exc).__name__})"])
        if case.mode == "live" and result.outcome in ("pass", "fail"):
            if result.cost_usd is None:
                blind = True
            else:
                spent += result.cost_usd
        results.append(result)
        if on_result:
            on_result(result)
    return results
