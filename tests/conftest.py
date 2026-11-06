import builtins
import hashlib
import io
import os
import shutil
from datetime import date
from pathlib import Path

import pytest

from opsdesk.adapters.yaml_kb import YamlKb
from opsdesk.agent.loop import Agent, AgentConfig
from opsdesk.agent.testing import ScriptedLLM
from opsdesk.config import load_config
from opsdesk.tools.builtin import build_tools
from opsdesk.tools.registry import ToolRegistry
from opsdesk.tracing import MemorySink, Tracer

ACME_CONFIG = Path(__file__).parent.parent / "examples" / "acme-agency" / "ops-desk.config.yaml"


@pytest.fixture(scope="session")
def acme_config():
    return load_config(ACME_CONFIG)


@pytest.fixture()
def kb(acme_config) -> YamlKb:
    return YamlKb.from_config(acme_config)


@pytest.fixture()
def agent_registry(kb) -> ToolRegistry:
    registry = ToolRegistry()
    for tool in build_tools(kb):
        registry.register(tool)
    return registry


@pytest.fixture()
def trace_sink() -> MemorySink:
    return MemorySink()


@pytest.fixture()
def make_agent(agent_registry, trace_sink):
    """Build an Agent on the Acme data with a scripted model and an in-memory trace."""

    def _make(responses, *, gateway=None, args_mode="hash", model="claude-sonnet-5-5", **cfg):
        llm = ScriptedLLM(responses, model=model)
        agent = Agent(
            llm,
            agent_registry,
            Tracer(trace_sink, args_mode=args_mode),
            business_name="Acme Agency",
            self_slug="acme-internal",
            gateway=gateway,
            config=AgentConfig(**cfg),
            today=date(2026, 11, 5),
        )
        return agent, llm

    return _make


# --- shared by the injection tests: a data-folder copy and a guard that records every write ---


def tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(root).as_posix().encode() + p.read_bytes())
    return h.hexdigest()


@pytest.fixture()
def desk(acme_config, tmp_path):
    data = tmp_path / "data"
    shutil.copytree(acme_config.data_dir, data)
    config = acme_config.model_copy(
        update={
            "data_dir": data,
            "proposals_dir": tmp_path / "proposals",
            "trace": acme_config.trace.model_copy(update={"dir": tmp_path / "traces"}),
        }
    )
    return config, data


@pytest.fixture()
def write_attempts(desk, monkeypatch):
    """Record (and refuse) every attempt to write, move or delete anything under the data folder."""
    _, data = desk
    root = data.resolve()
    attempts: list[str] = []

    def inside(path) -> bool:
        try:
            return root in Path(os.fspath(path)).resolve().parents or Path(path).resolve() == root
        except (TypeError, ValueError, OSError):
            return False

    real_open = builtins.open

    def guarded_open(file, mode="r", *args, **kwargs):
        if isinstance(file, (str, bytes, os.PathLike)) and inside(file):
            if any(c in mode for c in "wax+"):
                attempts.append(f"open({mode})")
                raise PermissionError("write to the data folder is forbidden in this test")
        return real_open(file, mode, *args, **kwargs)

    def guard_fs(name):
        real = getattr(os, name)

        def wrapper(path, *args, **kwargs):
            if inside(path):
                attempts.append(name)
                raise PermissionError("change to the data folder is forbidden in this test")
            return real(path, *args, **kwargs)

        monkeypatch.setattr(os, name, wrapper)

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(io, "open", guarded_open)
    for name in ("remove", "unlink", "rename", "replace", "rmdir"):
        guard_fs(name)
    return attempts
