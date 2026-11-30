# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Chat_Client against a real Runtime socket with the fake adapter (task 6.8).
Validates: Requirements 11.1, 11.2, 11.3, 11.7, 11.9, 11.12.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pixie_runtime.adapter import base
from pixie_runtime.adapter.fake import Emit, FakeAdapter
from pixie_runtime.chat import EXIT_OK, EXIT_UNAVAILABLE, run_chat
from pixie_runtime.client import RuntimeClient
from pixie_runtime.clock import Clock
from pixie_runtime.conversations import attach_conversations
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.results import insert_result
from pixie_runtime.rpc_tasks import attach_task_methods
from pixie_runtime.runtime import Runtime
from pixie_runtime.server import attach


class FixedClock(Clock):
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return 0.0


class ScriptedUI:
    """Feeds lines; a line starting with `wait:` blocks until that text was printed, then is dropped."""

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


@pytest.fixture
async def served(tmp_path: Path):
    paths = RuntimePaths(tmp_path / "h")
    paths.default_agent_instructions.parent.mkdir(parents=True)
    paths.default_agent_instructions.write_text("You are Pixie.\n")
    proj = tmp_path / "proj"
    proj.mkdir()
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    paths.config_file.write_text(f'[projects]\nallowed_roots = ["{proj}"]\n')
    clock = FixedClock()
    adapter = FakeAdapter(
        clock,
        script=(Emit(base.MESSAGE_DELTA, {"delta": "Hi "}), Emit(base.MESSAGE_DELTA, {"delta": "there"})),
        final_text="Hi there",
    )
    runtime = Runtime(paths, clock, notifier=lambda: None)
    attach(runtime)
    attach_task_methods(runtime)
    attach_conversations(runtime, adapter)
    runtime.start()
    serving = asyncio.create_task(runtime.serve())
    yield runtime, paths
    runtime.request_shutdown()
    await asyncio.wait_for(serving, 5)
    runtime.shutdown()


async def test_chat_shows_conversation_id_first_streams_reply_and_answers_status(served) -> None:
    _runtime, paths = served
    ui = ScriptedUI(["hello", "/status", "wait:Hi there", "/quit"])
    assert await asyncio.wait_for(run_chat(paths, ui), 10) == EXIT_OK
    text = "".join(ui.out)
    assert text.startswith("Conversation C-1\n")
    assert text.index("Conversation C-1") < text.index("Hi ")
    assert "unread Results: 0" in text
    assert "bye" in text


async def test_unread_count_resume_offer_and_result_marked_read_only_after_viewing(served) -> None:
    runtime, paths = served
    first = ScriptedUI(["hello", "wait:Hi there", "/quit"])
    await asyncio.wait_for(run_chat(paths, first), 10)
    async with RuntimeClient("cli", paths) as cli:
        proj = str(paths.home.parent / "proj")
        tid = (await cli.call("tasks.submit", {"request": "r", "project_dir": proj, "profile": "read-only"}))["id"]
    await runtime.store.run_async(lambda c: insert_result(c, tid, "succeeded", 1, summary="all done"))

    declined = ScriptedUI(["/results", "/quit"], answers=[False])
    await asyncio.wait_for(run_chat(paths, declined), 10)
    text = "".join(declined.out)
    assert "1 unread Result(s)" in text
    assert "Resume C-1" in text
    assert "Conversation C-2" in text  # not resumed without acceptance
    still = await runtime.store.run_async(lambda c: c.execute("SELECT read_at FROM results").fetchone()[0])
    assert still is None  # listing does not mark read

    accepted = ScriptedUI([f"/result T-{tid}", "/quit"], answers=[True])
    await asyncio.wait_for(run_chat(paths, accepted), 10)
    text = "".join(accepted.out)
    assert "Conversation C-1" in text and "you> hello" in text and "pixie> Hi there" in text
    assert "all done" in text
    read = await runtime.store.run_async(lambda c: c.execute("SELECT read_at FROM results").fetchone()[0])
    assert read is not None


async def test_unreachable_runtime_exits_non_zero_without_conversation(tmp_path: Path, capsys) -> None:
    paths = RuntimePaths(tmp_path / "none")
    ui = ScriptedUI(["hello"])
    assert await run_chat(paths, ui) == EXIT_UNAVAILABLE
    assert ui.out == []
    assert "unreachable" in capsys.readouterr().err
