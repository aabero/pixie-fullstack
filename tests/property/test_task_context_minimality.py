# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Property 26: Task context minimality and thread-as-context (task 6.17).

The part of the property about restored threads and external actions (a recorded Event or
verification result) belongs to recovery and is not covered here. This file covers the Task
context and the new backend thread, and the use of the stored thread reference when a chat
Conversation resumes.
"""
from __future__ import annotations

import asyncio
import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from pixie_runtime.adapter.fake import FakeAdapter
from pixie_runtime.clock import Clock
from pixie_runtime.config import load_config
from pixie_runtime.conversations import DELEGATION_PRECEDING_MESSAGES, ConversationService
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.results import ResultService
from pixie_runtime.store import Store
from pixie_runtime.tasks import TaskDefaults, TaskService
from pixie_runtime.worker import Worker


class FixedClock(Clock):
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return 0.0


async def _never(_s: float) -> None:
    await asyncio.Event().wait()


async def _settle(svc: ConversationService) -> None:
    for _ in range(200):
        runners = [a.task for a in svc._running.values() if a.task is not None]
        if not runners and not svc._waiting:
            return
        await asyncio.gather(*runners)
        await asyncio.sleep(0)
    raise AssertionError("chat lane did not settle")


def _tok(i: int) -> str:
    return f"tok{i:03d}z"  # fixed width: no token is a substring of another


# Extra messages inserted after the first chat exchange: (role, has_text).
_extra = st.lists(
    st.tuples(st.sampled_from(["user", "assistant", "system"]), st.booleans()), min_size=0, max_size=14
)


async def _drive(root: Path, extra: list[tuple[str, bool]], explicit: bool, picks: list[int]) -> None:
    proj = root / "proj"
    proj.mkdir()
    paths = RuntimePaths(root / "home")
    paths.default_agent_instructions.parent.mkdir(parents=True)
    paths.default_agent_instructions.write_text("I am Pixie.", encoding="utf-8")
    clock = FixedClock()
    store = Store.open(paths, clock)
    adapter = FakeAdapter(clock, final_text=_tok(1))
    tasks = TaskService(store, clock, paths, TaskDefaults(allowed_roots=(proj,)))
    svc = ConversationService(
        store, clock, paths, tasks, ResultService(store, clock), adapter_provider=lambda: adapter
    )
    worker = Worker(
        store=store, clock=clock, adapter=adapter, config=load_config(paths), paths=paths,
        instance_id="inst-1", sleep=_never, enforce_git_check=False,
    )  # fmt: skip
    try:
        cid = (await svc.create())["id"]
        # First chat exchange creates the chat thread.
        await svc.send_turn(cid, _tok(0))
        await _settle(svc)
        chat_ref = store.run(lambda c: c.execute("SELECT codex_thread_ref FROM conversations WHERE id = ?", (cid,)).fetchone()[0])
        assert chat_ref is not None

        def add(conn: Any) -> None:
            for n, (role, has_text) in enumerate(extra):
                seq = conn.execute("SELECT MAX(seq) + 1 FROM messages WHERE conversation_id = ?", (cid,)).fetchone()[0]
                conn.execute(
                    "INSERT INTO messages(conversation_id, seq, role, content, turn_id, status, created_at)"
                    " VALUES (?,?,?,?,NULL,'complete',1)",
                    (cid, seq, role, _tok(2 + n) if has_text else ""),
                )

        store.run(add)

        request = "REQtokz do the thing"
        all_msgs = store.run(
            lambda c: [dict(r) for r in c.execute("SELECT * FROM messages WHERE conversation_id = ? ORDER BY seq", (cid,))]
        )
        if explicit:
            chosen_ids = sorted({all_msgs[p % len(all_msgs)]["id"] for p in picks}) if picks else []
            out = await svc.delegate(cid, request, project_dir=str(proj), message_ids=chosen_ids or None)
            if chosen_ids:
                expected = [m for m in all_msgs if m["id"] in chosen_ids]
            else:
                expected = None
        else:
            out = await svc.delegate(cid, request, project_dir=str(proj))
            expected = None
        all_msgs = store.run(
            lambda c: [dict(r) for r in c.execute("SELECT * FROM messages WHERE conversation_id = ? ORDER BY seq", (cid,))]
        )
        if expected is None:  # default: the delegating message plus the six before it
            delegating = next(m for m in all_msgs if m["role"] == "user" and m["content"] == request)
            eligible = [
                m for m in all_msgs
                if m["seq"] <= delegating["seq"] and m["role"] in ("user", "assistant") and m["content"] != ""
            ]  # fmt: skip
            expected = eligible[-(DELEGATION_PRECEDING_MESSAGES + 1):]
            assert len(expected) <= DELEGATION_PRECEDING_MESSAGES + 1

        # Stored context: the request and the selected messages only.
        task = out["task"]
        assert set(task["context"]) == {"request", "message_ids", "excerpts"}
        assert task["context"]["request"] == request
        assert task["context"]["message_ids"] == [m["id"] for m in expected]
        assert task["context"]["excerpts"] == [
            {"id": m["id"], "seq": m["seq"], "role": m["role"], "text": m["content"]} for m in expected
        ]

        # The Task executes on its own new thread, with the selection only in its prompt.
        before = len(adapter.requests)
        assert await worker.run_next() is True
        assert len(adapter.requests) == before + 1
        req = adapter.requests[-1]
        assert req.resume_thread_ref is None
        attempt_ref = store.run(
            lambda c: c.execute("SELECT codex_thread_ref FROM attempts WHERE task_id = ?", (task["id"],)).fetchone()[0]
        )
        assert attempt_ref is not None and attempt_ref != chat_ref
        selected = {m["id"] for m in expected}
        for m in all_msgs:
            if m["content"] == "" or m["content"] == request:
                continue
            if m["id"] in selected:
                assert m["content"] in req.prompt
            else:
                assert m["content"] not in req.prompt
        assert request in req.prompt

        # The chat thread reference is the context when the Conversation resumes.
        await svc.send_turn(cid, "next message")
        await _settle(svc)
        chat_req = adapter.requests[-1]
        assert chat_req.resume_thread_ref == chat_ref
        assert chat_req.prompt == "next message"
        stored = json.loads(task_context := store.run(
            lambda c: c.execute("SELECT context_json FROM tasks WHERE id = ?", (task["id"],)).fetchone()[0]
        ))
        assert task_context and "thread" not in json.dumps(stored)
    finally:
        await svc.close()
        store.close()


# Feature: pixie-phase0-runtime, Property 26: Task context minimality and thread-as-context
# **Validates: Requirements 2.10, 3.9**
@settings(max_examples=100, deadline=None)
@given(
    extra=_extra,
    explicit=st.booleans(),
    picks=st.lists(st.integers(min_value=0, max_value=40), min_size=0, max_size=8),
)
def test_task_context_minimality_and_thread_as_context(
    extra: list[tuple[str, bool]], explicit: bool, picks: list[int]
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(_drive(Path(tmp), extra, explicit, picks))
