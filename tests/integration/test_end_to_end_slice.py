# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""End-to-end slice with the fake adapter (task 6.9).

Start the Runtime, chat `/task`, get the confirmation with the identifier, close the client, let the
Worker execute, reconnect, see the unread Result and ask about it in chat. The Task survives the
disconnect and appears in both chat and `pixie tasks show`.
Validates: Requirements 10.4, 12.2, 13.3, 19.5.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pixie_runtime.adapter import base
from pixie_runtime.adapter.fake import Emit, FakeAdapter
from pixie_runtime.chat import EXIT_OK, run_chat
from pixie_runtime.cli import main
from pixie_runtime.client import RuntimeClient
from pixie_runtime.clock import Clock
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.rpc_tasks import attach_task_methods
from pixie_runtime.runtime import Runtime, attach_adapter
from pixie_runtime.server import attach

FINAL = "The notes are summarized."
ANSWER = "The Result says the notes are summarized."


class FixedClock(Clock):
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return 0.0


class ScriptedUI:
    """Feeds lines; `wait:<text>` blocks until that text was printed, then is dropped."""

    def __init__(self, script: list[str], answers: list[bool] | None = None) -> None:
        self.script = script
        self.answers = answers or []
        self.out: list[str] = []
        self._changed = asyncio.Event()

    def _add(self, text: str) -> None:
        self.out.append(text)
        self._changed.set()

    def line(self, text: str) -> None:
        self._add(text + "\n")

    def stream(self, text: str) -> None:
        self._add(text)

    async def read_line(self, prompt: str) -> str | None:
        while self.script:
            item = self.script.pop(0)
            if not item.startswith("wait:"):
                return item
            needle = item[5:]
            while needle not in "".join(self.out):
                self._changed.clear()
                await asyncio.wait_for(self._changed.wait(), 5)
        return None

    async def confirm(self, question: str) -> bool:
        self.out.append(question)
        return self.answers.pop(0) if self.answers else False


async def _tick(seconds: float) -> None:
    """Injected Worker sleeper: yields to the loop, never waits a real poll interval."""
    await asyncio.sleep(0.005)


@pytest.fixture
async def served(tmp_path: Path) -> AsyncIterator[tuple[Runtime, RuntimePaths, FakeAdapter, Path]]:
    paths = RuntimePaths(tmp_path / "h")
    paths.default_agent_instructions.parent.mkdir(parents=True)
    paths.default_agent_instructions.write_text("You are Pixie.\n")
    proj = tmp_path / "proj"
    proj.mkdir()
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    paths.config_file.write_text(f'[projects]\nallowed_roots = ["{proj}"]\n')
    clock = FixedClock()
    adapter = FakeAdapter(clock, script=(Emit(base.MESSAGE_DELTA, {"delta": ANSWER}),), final_text=FINAL)
    runtime = Runtime(paths, clock, notifier=lambda: None)
    attach(runtime)
    attach_task_methods(runtime)
    attach_adapter(runtime, adapter, sleep=_tick, enforce_git_check=False)
    runtime.start()
    serving = asyncio.create_task(runtime.serve())
    try:
        yield runtime, paths, adapter, proj
    finally:
        runtime.request_shutdown()
        await asyncio.wait_for(serving, 5)
        runtime.shutdown()


async def _wait_state(paths: RuntimePaths, task_id: int, state: str) -> None:
    async with RuntimeClient("cli", paths) as client:
        for _ in range(1000):
            rows = await client.call("tasks.list", {})
            rows = rows if isinstance(rows, list) else rows.get("tasks", [])
            if any(int(r["id"]) == task_id and r["state"] == state for r in rows):
                return
            await asyncio.sleep(0.005)
    raise AssertionError(f"Task {task_id} never reached {state}")


async def test_chat_task_survives_disconnect_and_result_is_read_in_a_new_session(served, capsys) -> None:
    _runtime, paths, adapter, proj = served

    # 1. chat /task: the confirmation carries the identifier; then the client closes.
    first = ScriptedUI([f"/task --project {proj} --profile read-only summarize my notes", "wait:T-1", "/quit"])
    assert await asyncio.wait_for(run_chat(paths, first), 10) == EXIT_OK
    assert "T-1" in "".join(first.out)

    # 2. the Worker executes with nobody connected.
    await asyncio.wait_for(_wait_state(paths, 1, "succeeded"), 10)
    assert len(adapter.requests) == 1
    assert "summarize my notes" in adapter.requests[0].prompt

    # 3. reconnect: the unread Result is announced; read it and ask about it in chat.
    second = ScriptedUI(["/tasks", "/result T-1", "what did the task find?", "wait:" + ANSWER, "/quit"], answers=[True])
    assert await asyncio.wait_for(run_chat(paths, second), 10) == EXIT_OK
    text = "".join(second.out)
    assert "1 unread Result(s)" in text
    assert "T-1" in text and "succeeded" in text  # the Task is listed in chat
    assert FINAL in text  # the Result text
    assert ANSWER in text  # the chat answer streamed after the question
    assert len(adapter.requests) == 2  # the chat question ran as a conversation turn

    # 4. the same Task and its Result are visible through the Task_CLI.
    code = await asyncio.to_thread(main, ["tasks", "show", "1"], paths=paths)
    shown = capsys.readouterr().out
    assert code == 0
    assert "Task 1" in shown and "succeeded" in shown and "summarize my notes" in shown
    code = await asyncio.to_thread(main, ["results", "latest"], paths=paths)
    assert code == 0
    assert FINAL in capsys.readouterr().out
