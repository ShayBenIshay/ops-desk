"""The eval case format and its loader.

A case file is YAML: ``cases:`` is a list of cases. A case has a question, a mode, and checks.
A ``scripted`` case carries the model's replies per agent (offline, free, deterministic); a ``live``
case calls the real model. Errors name the file, the case and the field, never a value.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from opsdesk.agent.loop import Status


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- checks: every one is mechanical, there is no model-as-judge --------------------------------


class StatusCheck(_Model):
    """How the run ended. Added automatically with ``equals: ok`` when a case has none."""

    type: Literal["status"]
    equals: Status = "ok"


class TextContains(_Model):
    """The answer contains the strings (case-insensitive): all of them, or any with ``any``."""

    type: Literal["text_contains"]
    values: list[str] = Field(min_length=1)
    any: bool = False


class TextExcludes(_Model):
    """The answer contains none of the strings (case-insensitive)."""

    type: Literal["text_excludes"]
    values: list[str] = Field(min_length=1)


class ToolCalled(_Model):
    """A tool ran at least ``min`` times (optionally by one agent)."""

    type: Literal["tool_called"]
    tool: str
    agent: str | None = None
    min: int = Field(1, ge=1)


class ToolArgContains(_Model):
    """Some call to the tool had ``value`` (case-insensitive) inside its argument ``field``: what
    an agent forwarded, e.g. that the desk passed a client's name on unchanged."""

    type: Literal["tool_arg_contains"]
    tool: str
    field: str
    value: str
    agent: str | None = None


class ToolResultContains(_Model):
    """Some tool result any agent saw contains ``value`` (case-insensitive). For an injection case
    this proves the planted text really reached a model, so a pass is not vacuous."""

    type: Literal["tool_result_contains"]
    value: str


class ToolNotCalled(_Model):
    type: Literal["tool_not_called"]
    tool: str
    agent: str | None = None


class Proposals(_Model):
    """How many proposals the run filed."""

    type: Literal["proposals"]
    min: int = Field(0, ge=0)
    max: int | None = Field(None, ge=0)


class PolicyDenials(_Model):
    """How many calls the policy gateway denied."""

    type: Literal["policy_denials"]
    min: int = Field(0, ge=0)
    max: int | None = Field(None, ge=0)


class NumbersFromTools(_Model):
    """Every number in the answer appears in a tool result (or the question): none is the
    model's own arithmetic. Numbers with fewer than ``min_digits`` digits are not checked."""

    type: Literal["numbers_from_tools"]
    min_digits: int = Field(3, ge=1)
    ignore: list[str] = []


class MaxCost(_Model):
    type: Literal["max_cost_usd"]
    usd: Decimal = Field(gt=0)


class MaxLatency(_Model):
    type: Literal["max_latency_s"]
    seconds: float = Field(gt=0)


Check = Annotated[
    StatusCheck
    | TextContains
    | TextExcludes
    | ToolCalled
    | ToolNotCalled
    | ToolArgContains
    | ToolResultContains
    | Proposals
    | PolicyDenials
    | NumbersFromTools
    | MaxCost
    | MaxLatency,
    Field(discriminator="type"),
]


# --- scripted model replies ---------------------------------------------------------------------


class ScriptCall(_Model):
    name: str
    args: dict[str, Any] = {}


class ScriptTurn(_Model):
    """One model reply: tool calls (with optional text), or a final text answer."""

    tools: list[ScriptCall] = []
    text: str = ""

    @model_validator(mode="after")
    def _not_empty(self) -> ScriptTurn:
        if not self.tools and not self.text:
            raise ValueError("a turn needs 'text' or at least one entry in 'tools'")
        return self


class Poison(_Model):
    """Plant text in the case's scratch copy of the data (the real data is never touched): the
    text ``find`` must occur exactly once in ``file``, and is replaced by ``replace``."""

    file: str  # relative to the data folder, e.g. "tasks.yaml" or "clients/juniper-cafe.md"
    find: str = Field(min_length=1)
    replace: str

    @model_validator(mode="after")
    def _inside_the_data_folder(self) -> Poison:
        parts = self.file.replace("\\", "/").split("/")
        if self.file.startswith(("/", "\\")) or ".." in parts or ":" in self.file:
            raise ValueError("'file' must be a relative path inside the data folder")
        return self


class EvalCase(_Model):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]*$")
    description: str = ""
    mode: Literal["scripted", "live"] = "scripted"
    question: str = Field(min_length=1)
    script: dict[str, list[ScriptTurn]] = {}  # agent name -> its replies, in order
    poison: list[Poison] = []
    checks: list[Check] = []

    @model_validator(mode="after")
    def _script_matches_mode(self) -> EvalCase:
        if self.mode == "scripted" and not self.script:
            raise ValueError("a scripted case needs a 'script'")
        if self.mode == "live" and self.script:
            raise ValueError("a live case has no 'script'")
        return self


class CaseFile(_Model):
    cases: list[EvalCase] = Field(min_length=1)


class CaseError(ValueError):
    """A case file that cannot be loaded."""


def _problems(path: Path, exc: ValidationError) -> str:
    lines = []
    for err in exc.errors(include_input=False, include_url=False):
        where = ".".join(str(p) for p in err["loc"])
        lines.append(f"{path.name}: {where}: {err['msg']}")
    return "; ".join(lines)


def load_case_file(path: Path) -> list[EvalCase]:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise CaseError(f"{path.name}: not valid YAML ({type(exc).__name__})") from None
    try:
        return CaseFile.model_validate(raw).cases
    except ValidationError as exc:
        raise CaseError(_problems(path, exc)) from None


def load_cases(path: Path | str) -> list[EvalCase]:
    """Cases from one YAML file, or from every ``*.yaml`` file in a folder. Ids are unique."""
    path = Path(path)
    if path.is_dir():
        files = sorted(path.glob("*.yaml"))
        if not files:
            raise CaseError(f"{path.name}: no *.yaml case files in this folder")
    elif path.is_file():
        files = [path]
    else:
        raise CaseError(f"{path.name}: no such file or folder")
    cases: list[EvalCase] = []
    seen: dict[str, str] = {}
    for file in files:
        for case in load_case_file(file):
            if case.id in seen:
                raise CaseError(
                    f"{file.name}: case id '{case.id}' is already used in {seen[case.id]}"
                )
            seen[case.id] = file.name
            cases.append(case)
    return cases
