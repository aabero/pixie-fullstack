# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Property 25: Instruction presence and isolation (task 6.15; Requirements 3.2, 3.16)."""
from __future__ import annotations

import asyncio
import itertools
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from pixie_runtime.adapter.base import AdapterCapabilities
from pixie_runtime.adapter.fake import FakeAdapter
from pixie_runtime.clock import Clock
from pixie_runtime.config import load_config
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.prompts import (
    ISOLATION_THREAD_CONFIG,
    PromptParts,
    UnsafeWorkingDirectory,
    prepare_execution,
)
from pixie_runtime.redaction import Redactor
from pixie_runtime.store import Store
from pixie_runtime.tasks import TaskDefaults, TaskService
from pixie_runtime.worker import Worker

STRATEGIES = ["explicit", "codex_home", "inline"]
REPO_CANARY = "REPO-DEV-RULES-CANARY"
PROJECT_CANARY = "PROJECT-AGENTS-CANARY"

# Plain words only: nothing here can look like a credential to the Redactor.
_words = st.text(alphabet="abcdefghijklmnopqrstuvwxyz ", min_size=3, max_size=60).filter(lambda s: s.strip())
_instructions = _words.map(lambda s: "INSTR " + s.strip())
_requests = _words.map(lambda s: "do " + s.strip())

_counter = itertools.count()


class FakeClock(Clock):
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return 1000.0


def _layout(base: Path) -> dict[str, Path]:
    """A repo checkout with dev rules, a Project_Directory with an AGENTS.md, and a Runtime_Home
    outside both (the production shape)."""
    repo = base / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "AGENTS.md").write_text(REPO_CANARY, encoding="utf-8")
    (repo / "CLAUDE.md").write_text(REPO_CANARY, encoding="utf-8")
    project = base / "project"
    project.mkdir()
    (project / "AGENTS.md").write_text(PROJECT_CANARY, encoding="utf-8")
    return {"repo": repo, "project": project, "home": base / "home"}


def _assert_isolated(cwd: str, repo: Path, project: Path) -> None:
    real = Path(cwd).resolve()
    for parent in (real, *real.parents):
        assert not (parent / ".git").exists(), "inside a Git work tree"
    assert repo.resolve() not in (real, *real.parents)
    assert project.resolve() not in (real, *real.parents)
    assert real not in project.resolve().parents


def _assert_instructions(strategy: str, text: str, instructions: str, prompt: str, codex_home: Path) -> None:
    if strategy == "explicit":
        assert instructions == text
        assert text not in prompt
    elif strategy == "codex_home":
        assert instructions == ""
        assert (codex_home / "AGENTS.md").read_text(encoding="utf-8") == text
        assert text not in prompt
    else:
        assert instructions == ""
        head = f"## Pixie instructions\n{text}"
        assert prompt.startswith(head)
        # the instructions come before the first Task prompt content
        assert prompt.index(text) < prompt.index("## Task request")
    assert REPO_CANARY not in instructions + prompt
    assert PROJECT_CANARY not in instructions + prompt


# Feature: pixie-phase0-runtime, Property 25: Instruction presence and isolation
# **Validates: Requirements 3.2, 3.16**
@settings(max_examples=100, deadline=None)
@given(strategy=st.sampled_from(STRATEGIES), text=_instructions, request=_requests)
def test_prepare_execution_presence_and_isolation(strategy, text, request):
    with tempfile.TemporaryDirectory() as tmp:
        d = _layout(Path(tmp))
        instr = d["home"] / "config" / "instructions.md"
        instr.parent.mkdir(parents=True)
        instr.write_text(text, encoding="utf-8")
        codex_home = d["home"] / "codex"
        work = d["home"] / "results" / f"t{next(_counter)}"
        out = prepare_execution(
            capabilities=AdapterCapabilities(instruction_injection=strategy),
            instructions_path=instr,
            parts=PromptParts(request, str(d["project"]), str(work), "read-only"),
            workdir=work,
            runtime_home=d["home"],
            redactor=Redactor(),
            codex_home=codex_home,
            repository=d["repo"],
        )
        assert out.strategy == strategy
        assert out.thread_config == ISOLATION_THREAD_CONFIG
        assert out.thread_config["project_doc_max_bytes"] == 0
        _assert_instructions(strategy, text, out.instructions, out.prompt, codex_home)
        assert out.prompt.index(request) > (out.prompt.index(text) if strategy == "inline" else -1)
        _assert_isolated(out.cwd, d["repo"], d["project"])


# Feature: pixie-phase0-runtime, Property 25: Instruction presence and isolation
# **Validates: Requirements 3.16**
@settings(max_examples=100, deadline=None)
@given(
    where=st.sampled_from(["repo", "repo_sub", "project", "project_sub", "outside_home", "home_git"]),
    strategy=st.sampled_from(STRATEGIES),
)
def test_unsafe_working_directories_are_refused(where, strategy):
    with tempfile.TemporaryDirectory() as tmp:
        d = _layout(Path(tmp))
        d["home"].mkdir()
        (d["home"] / "gitty").mkdir()
        (d["home"] / "gitty" / ".git").mkdir()
        instr = d["home"] / "i.md"
        instr.write_text("INSTR x", encoding="utf-8")
        unsafe = {
            "repo": d["repo"],
            "repo_sub": d["repo"] / "sub" / "w",
            "project": d["project"],
            "project_sub": d["project"] / "w",
            "outside_home": Path(tmp) / "elsewhere",
            "home_git": d["home"] / "gitty" / "w",
        }[where]
        with pytest.raises(UnsafeWorkingDirectory):
            prepare_execution(
                capabilities=AdapterCapabilities(instruction_injection=strategy),
                instructions_path=instr,
                parts=PromptParts("r", str(d["project"]), str(unsafe), "read-only"),
                workdir=unsafe,
                runtime_home=d["home"],
                redactor=Redactor(),
                codex_home=d["home"] / "codex",
                repository=d["repo"],
            )


async def _run_worker(strategy: str, text: str, request: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        d = _layout(Path(tmp))
        paths = RuntimePaths(d["home"])
        paths.default_agent_instructions.parent.mkdir(parents=True)
        paths.default_agent_instructions.write_text(text, encoding="utf-8")
        clock = FakeClock()
        store = Store.open(paths, clock)
        try:
            service = TaskService(store, clock, paths, TaskDefaults(allowed_roots=(d["project"],)))
            service.create(request=request, project_dir=str(d["project"]), profile="read-only")
            caps = AdapterCapabilities(sandbox_read_only=True, instruction_injection=strategy)
            adapter = FakeAdapter(clock, capabilities=caps)
            config = load_config(paths)

            async def never(_s: float) -> None:
                await asyncio.Event().wait()

            worker = Worker(
                store=store, clock=clock, adapter=adapter, config=config, paths=paths,
                instance_id="inst-1", sleep=never,
            )  # fmt: skip
            assert await worker.run_next() is True
            assert len(adapter.requests) == 1
            req = adapter.requests[0]
            _assert_instructions(strategy, text, req.instructions, req.prompt, config.codex_home)
            assert request in req.prompt
            assert req.cwd == req.sandbox.cwd
            assert req.thread_config == ISOLATION_THREAD_CONFIG
            assert req.thread_config["project_doc_max_bytes"] == 0
            _assert_isolated(req.cwd, d["repo"], d["project"])
        finally:
            store.close()


# Feature: pixie-phase0-runtime, Property 25: Instruction presence and isolation
# **Validates: Requirements 3.2, 3.16**
@settings(max_examples=100, deadline=None)
@given(strategy=st.sampled_from(STRATEGIES), text=_instructions, request=_requests)
def test_worker_requests_carry_instructions_and_safe_cwd(strategy, text, request):
    asyncio.run(_run_worker(strategy, text, request))
