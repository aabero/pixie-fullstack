# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Prompt assembly and instruction isolation (requirements 3.2, 3.3, 3.9, 3.16, 1.12)."""
from __future__ import annotations

from pathlib import Path

import pytest

from pixie_runtime.adapter.base import AdapterCapabilities
from pixie_runtime.prompts import (
    ISOLATION_THREAD_CONFIG,
    ConversationExcerpt,
    InstructionsUnavailable,
    PromptParts,
    UnsafeWorkingDirectory,
    build_first_prompt,
    check_working_directory,
    prepare_execution,
    read_instructions,
)
from pixie_runtime.redaction import Redactor


def _parts(project: Path, results: Path, **kw) -> PromptParts:
    return PromptParts(
        request="summarise notes",
        project_directory=str(project),
        results_location=str(results),
        profile="read-only",
        **kw,
    )


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    instr = home / "agent" / "AGENTS.md"
    instr.parent.mkdir()
    instr.write_text("I am Pixie.", encoding="utf-8")
    return home, project, instr


def _prep(env, injection="explicit", **kw):
    home, project, instr = env
    work = home / "results" / "t1"
    return prepare_execution(
        capabilities=AdapterCapabilities(instruction_injection=injection),
        instructions_path=instr,
        parts=_parts(project, work),
        workdir=work,
        runtime_home=home,
        redactor=Redactor(),
        **kw,
    )


def test_explicit_strategy_sets_instructions_and_isolation_config(env):
    out = _prep(env)
    assert out.instructions == "I am Pixie."
    assert "I am Pixie." not in out.prompt
    assert out.thread_config["project_doc_max_bytes"] == 0
    assert out.thread_config == ISOLATION_THREAD_CONFIG
    assert Path(out.cwd).is_dir()


def test_inline_prepends_instructions_before_first_prompt(env):
    out = _prep(env, "inline")
    assert out.instructions == ""
    assert out.prompt.index("I am Pixie.") < out.prompt.index("summarise notes")


@pytest.mark.parametrize("injection", ["none", "codex_home"])
def test_unavailable_strategy_degrades_to_inline(env, injection):
    out = _prep(env, injection)  # codex_home without a home path degrades too
    assert out.strategy == "inline"
    assert "I am Pixie." in out.prompt


def test_codex_home_strategy_writes_global_file(env, tmp_path):
    ch = tmp_path / "codexhome"
    out = _prep(env, "codex_home", codex_home=ch)
    assert out.instructions == "" and "I am Pixie." not in out.prompt
    assert (ch / "AGENTS.md").read_text(encoding="utf-8") == "I am Pixie."


def test_instructions_read_fresh_each_execution(env):
    assert _prep(env).instructions == "I am Pixie."
    env[2].write_text("changed", encoding="utf-8")
    assert _prep(env).instructions == "changed"


def test_unreadable_instructions_raise_and_create_nothing(env):
    home, _, instr = env
    instr.unlink()
    with pytest.raises(InstructionsUnavailable) as exc:
        _prep(env)
    assert exc.value.category == "instructions_unavailable"
    assert not (home / "results").exists()


def test_empty_instructions_unavailable(tmp_path):
    f = tmp_path / "A.md"
    f.write_text("  \n", encoding="utf-8")
    with pytest.raises(InstructionsUnavailable):
        read_instructions(f)


def test_first_prompt_section_order():
    parts = PromptParts(
        request="REQ", project_directory="/p", results_location="/r", profile="read-only",
        excerpts=(ConversationExcerpt("user", "hello"),), preferences="PREFS",
        ledger=("fact one",), vault_path="/v",
    )
    p = build_first_prompt(parts)
    marks = ["unattended", "REQ", "hello", "PREFS", "Project directory", "fact one"]
    positions = [p.index(m) for m in marks]
    assert positions == sorted(positions)
    assert "quoted data" in p


def test_prompt_is_redacted(env):
    home, project, instr = env
    secret = "SYN~topsecretvalue123"
    work = home / "results" / "t1"
    out = prepare_execution(
        capabilities=AdapterCapabilities(instruction_injection="explicit"),
        instructions_path=instr,
        parts=PromptParts(f"use {secret}", str(project), str(work), "read-only"),
        workdir=work,
        runtime_home=home,
        redactor=Redactor([("api_key", secret)]),
    )
    assert secret not in out.prompt


def test_workdir_rejections(tmp_path):
    home = tmp_path / "home"
    project = tmp_path / "proj"
    repo = tmp_path / "repo"
    for d in (home, project, repo):
        d.mkdir()
    with pytest.raises(UnsafeWorkingDirectory):  # outside the Runtime_Home
        check_working_directory(project / "w", home, project_directory=project)
    with pytest.raises(UnsafeWorkingDirectory):  # the home itself
        check_working_directory(home, home)
    (home / ".git").mkdir()  # home inside a Git work tree
    with pytest.raises(UnsafeWorkingDirectory):
        check_working_directory(home / "results" / "t", home)
    check_working_directory(home / "results" / "t", home, enforce_git_check=False)


def test_workdir_inside_repository_or_project_rejected(tmp_path):
    repo = tmp_path / "repo"
    home = repo / ".pixie-dev"
    project = home / "p"
    project.mkdir(parents=True)
    with pytest.raises(UnsafeWorkingDirectory):
        check_working_directory(home / "results" / "t", home, repository=repo)
    with pytest.raises(UnsafeWorkingDirectory):
        check_working_directory(project / "w", home, project_directory=project, enforce_git_check=False)
