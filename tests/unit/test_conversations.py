# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Conversation lane, delegation and slash commands (task 6.6).

Validates: Requirements 3.9, 10.6, 11.1, 11.3 to 11.8, 11.10, 12.1 to 12.4, 12.7, 12.8.
Uses the fake adapter and an injected Clock; no real sleeps.
"""
from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pixie_runtime import protocol
from pixie_runtime.adapter import base
from pixie_runtime.adapter.base import ApplicationEvent, ExecutionHandle
from pixie_runtime.adapter.fake import Emit, FakeAdapter
from pixie_runtime.clock import Clock
from pixie_runtime.conversations import (
    ConversationService,
    _insert_message,
    parse_ref,
    parse_slash,
)
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.protocol import ProtocolError
from pixie_runtime.repo import epoch_ms
from pixie_runtime.results import ResultService
from pixie_runtime.store import Store, StoreError
from pixie_runtime.tasks import InvalidArgument, TaskDefaults, TaskService


class TickClock(Clock):
    def __init__(self) -> None:
        self.t = datetime(2026, 1, 1, tzinfo=UTC)

    def now(self) -> datetime:
        return self.t

    def monotonic(self) -> float:
        return 0.0

    def tick(self) -> None:
        self.t += timedelta(seconds=1)


class GateAdapter(FakeAdapter):
    """Holds each reply after its first delta until `gate` is set or the turn is cancelled."""

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.gate = asyncio.Event()

    def observe(self, h: ExecutionHandle) -> AsyncIterator[ApplicationEvent]:
        inner = super().observe(h)

        async def gen() -> AsyncIterator[ApplicationEvent]:
            async for ev in inner:
                yield ev
                if ev.kind == base.MESSAGE_DELTA:
                    await self.gate.wait()

        return gen()

    async def request_cancel(self, h: ExecutionHandle) -> None:
        await super().request_cancel(h)
        self.gate.set()


class BreakingAdapter(FakeAdapter):
    """The reply stream fails after the first delta."""

    def observe(self, h: ExecutionHandle) -> AsyncIterator[ApplicationEvent]:
        inner = super().observe(h)

        async def gen() -> AsyncIterator[ApplicationEvent]:
            async for ev in inner:
                yield ev
                if ev.kind == base.MESSAGE_DELTA:
                    raise OSError("stream broke")

        return gen()


class FailingTasks(TaskService):
    def create(self, **kwargs: Any) -> dict[str, Any]:
        raise StoreError("simulated commit failure")


DELTAS = (Emit(base.MESSAGE_DELTA, {"delta": "Hel"}), Emit(base.MESSAGE_DELTA, {"delta": "lo"}))


@pytest.fixture
def clock() -> TickClock:
    return TickClock()


@pytest.fixture
def paths(tmp_path: Path) -> RuntimePaths:
    return RuntimePaths(tmp_path / "home")


@pytest.fixture
def store(paths: RuntimePaths, clock: TickClock):
    s = Store.open(paths, clock)
    yield s
    s.close()


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    d = tmp_path / "proj"
    d.mkdir()
    return d


class Harness:
    def __init__(self, store: Store, clock: TickClock, paths: RuntimePaths, proj: Path) -> None:
        self.store, self.clock, self.paths, self.proj = store, clock, paths, proj
        self.events: list[tuple[str, Any]] = []
        self._changed = asyncio.Event()
        self.tasks = TaskService(store, clock, paths, TaskDefaults(allowed_roots=(proj,)))

    async def publish(self, name: str, data: Any) -> None:
        self.events.append((name, data))
        self._changed.set()

    def service(self, adapter: Any, **kw: Any) -> ConversationService:
        tasks = kw.pop("tasks", self.tasks)
        return ConversationService(
            self.store, self.clock, self.paths, tasks, ResultService(self.store, self.clock),
            adapter_provider=lambda: adapter, publish=self.publish, **kw,
        )  # fmt: skip

    def names(self, name: str) -> list[Any]:
        return [d for n, d in self.events if n == name]

    async def until(self, pred: Callable[[], bool]) -> None:
        """Wait for a published event; the 5 s bound only guards against a hang."""
        while not pred():
            self._changed.clear()
            await asyncio.wait_for(self._changed.wait(), 5)

    async def idle(self, svc: ConversationService) -> None:
        for _ in range(500):
            runners = [a.task for a in svc._running.values() if a.task is not None]
            if not runners and not svc._waiting:
                await asyncio.sleep(0)
                return
            await asyncio.gather(*runners)
            await asyncio.sleep(0)
        raise AssertionError("lane did not become idle")


@pytest.fixture
def h(store: Store, clock: TickClock, paths: RuntimePaths, proj: Path) -> Harness:
    return Harness(store, clock, paths, proj)


# ---- parsing -----------------------------------------------------------------------------------
def test_parse_slash_task_options_and_plain_text() -> None:
    c = parse_slash('/task --project "/a b" --profile workspace-write  summarise "x" now')
    assert (c.name, c.args) == ("task", 'summarise "x" now')
    assert c.options == {"project": "/a b", "profile": "workspace-write"}
    assert parse_slash("/NEW  my title").args == "my title"
    assert parse_slash("/quit").args == ""


@pytest.mark.parametrize("line", ["hello", "/", "/ x", ""])
def test_parse_slash_rejects_non_commands(line: str) -> None:
    with pytest.raises(ProtocolError) as ei:
        parse_slash(line)
    assert ei.value.code == protocol.INVALID_ARGUMENT


def test_parse_ref() -> None:
    assert parse_ref("C", "C-7") == parse_ref("C", "7") == parse_ref("C", "c-7") == 7
    with pytest.raises(ProtocolError):
        parse_ref("C", "T-7")


# ---- conversations ----------------------------------------------------------------------------
async def test_new_conversations_get_distinct_ids_and_leave_earlier_ones_unchanged(h: Harness) -> None:
    svc = h.service(FakeAdapter(h.clock, script=DELTAS))
    first = await svc.create("one")
    await svc.send_turn(first["id"], "hi")
    await h.idle(svc)
    before = await svc.messages(first["id"])
    second = await svc.create()
    assert second["id"] != first["id"]
    assert await svc.messages(first["id"]) == before
    assert {c["id"] for c in await svc.list()} == {first["id"], second["id"]}


async def test_turn_streams_deltas_and_persists_final_reply(h: Harness) -> None:
    svc = h.service(FakeAdapter(h.clock, script=DELTAS, final_text="Hello"))
    conv = await svc.create()
    sent = await svc.send_turn(conv["id"], "hi")
    assert sent["queued"] is False and sent["position"] == 0
    await h.idle(svc)
    assert [d["delta"] for d in h.names("message_delta")] == ["Hel", "lo"]
    msgs = await svc.messages(conv["id"])
    assert [(m["role"], m["content"], m["status"]) for m in msgs] == [
        ("user", "hi", "complete"),
        ("assistant", "Hello", "complete"),
    ]
    fin = h.names("turn_finished")[-1]
    assert fin["state"] == "complete" and fin["incomplete"] is False
    names = [n for n, _ in h.events]
    assert names.index("turn_started") < names.index("message_delta") < names.index("turn_finished")


async def test_thread_ref_is_persisted_and_conversation_becomes_resumable(h: Harness) -> None:
    svc = h.service(FakeAdapter(h.clock))
    conv = await svc.create()
    assert await svc.latest_resumable() is None
    await svc.send_turn(conv["id"], "hi")
    await h.idle(svc)
    latest = await svc.latest_resumable()
    assert latest is not None and latest["id"] == conv["id"] and latest["resumable"] is True
    assert "codex_thread_ref" not in latest


async def test_stream_failure_keeps_partial_reply_and_next_turn_is_accepted(h: Harness) -> None:
    svc = h.service(BreakingAdapter(h.clock, script=DELTAS))
    conv = await svc.create()
    await svc.send_turn(conv["id"], "hi")
    await h.idle(svc)
    msgs = await svc.messages(conv["id"])
    assert (msgs[-1]["role"], msgs[-1]["content"], msgs[-1]["status"]) == ("assistant", "Hel", "partial")
    fin = h.names("turn_finished")[-1]
    assert fin["state"] == "failed" and fin["incomplete"] is True
    again = await svc.send_turn(conv["id"], "again")
    assert again["turn_id"] != fin["turn_id"]
    await h.idle(svc)


# ---- ordering and the queued indicator -------------------------------------------------------------
async def test_turns_of_one_conversation_run_one_at_a_time_in_order(h: Harness) -> None:
    adapter = GateAdapter(h.clock, script=DELTAS)
    svc = h.service(adapter, max_concurrent_turns=2)
    conv = await svc.create()
    first = await svc.send_turn(conv["id"], "one")
    second = await svc.send_turn(conv["id"], "two")
    assert first["queued"] is False
    assert second["queued"] is True and second["position"] == 1 and second["state"] == "queued"
    await h.until(lambda: len(h.names("message_delta")) == 1)
    assert len(adapter.requests) == 1  # the second turn did not start although a slot is free
    assert {"conversation_id": conv["id"], "turn_id": second["turn_id"], "position": 1} in h.names("turn_queued")
    adapter.gate.set()
    await h.idle(svc)
    assert [r.prompt for r in adapter.requests][0] == "one"
    started = [d["turn_id"] for d in h.names("turn_started")]
    assert started == [first["turn_id"], second["turn_id"]]
    roles = [(m["role"], m["status"]) for m in await svc.messages(conv["id"])]
    assert roles.count(("assistant", "complete")) == 2


async def test_global_slot_limit_queues_other_conversations_with_position(h: Harness) -> None:
    adapter = GateAdapter(h.clock, script=DELTAS)
    svc = h.service(adapter, max_concurrent_turns=1)
    a, b, c = (await svc.create())["id"], (await svc.create())["id"], (await svc.create())["id"]
    await svc.send_turn(a, "a")
    rb = await svc.send_turn(b, "b")
    rc = await svc.send_turn(c, "c")
    assert (rb["queued"], rb["position"]) == (True, 1)
    assert (rc["queued"], rc["position"]) == (True, 2)
    adapter.gate.set()
    await h.idle(svc)
    assert [d["conversation_id"] for d in h.names("turn_started")] == [a, b, c]


# ---- context ---------------------------------------------------------------------------------------
async def test_follow_up_resumes_the_thread_without_reseeding(h: Harness) -> None:
    adapter = FakeAdapter(h.clock, script=DELTAS)
    svc = h.service(adapter)
    conv = await svc.create()
    await svc.send_turn(conv["id"], "first")
    await h.idle(svc)
    await svc.send_turn(conv["id"], "second")
    await h.idle(svc)
    assert adapter.requests[0].resume_thread_ref is None
    assert adapter.requests[1].resume_thread_ref == "fake-thread-1"
    assert adapter.requests[1].prompt == "second"
    assert h.names("context_warning") == []


async def test_without_thread_resume_last_n_messages_seed_a_new_thread_with_warning(h: Harness) -> None:
    caps = dataclasses.replace(base.SPIKE_CAPABILITIES, thread_resume=False)
    adapter = FakeAdapter(h.clock, capabilities=caps, script=DELTAS, final_text="reply")
    svc = h.service(adapter, context_messages=2)
    conv = await svc.create()
    for text in ("m1", "m2", "m3"):
        await svc.send_turn(conv["id"], text)
        await h.idle(svc)
    last = adapter.requests[2]
    assert last.resume_thread_ref is None
    assert "[user] m2" in last.prompt and "[assistant] reply" in last.prompt
    assert "m1" not in last.prompt  # only the last N=2 stored messages
    assert last.prompt.endswith("Current message:\nm3")
    assert [w["reason"] for w in h.names("context_warning")] == ["thread_resume_unsupported"] * 2

    def _events(conn):
        return [r["type"] for r in conn.execute("SELECT type FROM events WHERE conversation_id = ?", (conv["id"],))]

    assert (await h.store.run_async(_events)).count("context_fallback") == 2


async def test_chat_turn_is_read_only_and_declines_any_approval_request(h: Harness) -> None:
    from pixie_runtime.adapter.fake import AwaitApproval

    adapter = FakeAdapter(h.clock, script=(AwaitApproval("ap-1", {"command": "rm x"}),), final_text="ok")
    svc = h.service(adapter)
    conv = await svc.create()
    await svc.send_turn(conv["id"], "do it")
    await h.idle(svc)
    req = adapter.requests[0]
    assert req.sandbox.mode == "read-only" and req.sandbox.approval_policy == "never"
    assert req.sandbox.writable_roots == ()
    assert adapter.decisions == {"ap-1": "decline"}
    rows = await h.store.run_async(lambda c: [r["type"] for r in c.execute("SELECT type FROM events")])
    assert "chat_approval_declined" in rows


# ---- cancellation ----------------------------------------------------------------------------------
async def test_cancelling_a_running_turn_stops_only_that_turn_and_touches_no_task(h: Harness) -> None:
    adapter = GateAdapter(h.clock, script=DELTAS)
    svc = h.service(adapter)
    conv = await svc.create()
    task = h.tasks.create(request="keep", project_dir=str(h.proj), profile="read-only", kind="cli")
    sent = await svc.send_turn(conv["id"], "hi")
    await h.until(lambda: len(h.names("message_delta")) == 1)
    out = await svc.cancel_turn(conv["id"])
    assert out == {"cancelled": True, "turn_id": sent["turn_id"], "state": "cancelling"}
    await h.idle(svc)
    assert adapter.cancel_requests == ["fake-attempt-1"]
    fin = h.names("turn_finished")[-1]
    assert fin["state"] == "cancelled" and fin["incomplete"] is True
    msgs = await svc.messages(conv["id"])
    assert (msgs[-1]["content"], msgs[-1]["status"]) == ("Hello", "partial")  # everything received before the stop is kept
    assert h.tasks.get(task["id"]) == task
    assert await svc.cancel_turn(conv["id"]) == {
        "cancelled": False, "reason": "no_unfinished_turn", "conversation_id": conv["id"],
    }  # fmt: skip


async def test_cancelling_a_queued_turn_never_starts_it(h: Harness) -> None:
    adapter = GateAdapter(h.clock, script=DELTAS)
    svc = h.service(adapter)
    a, b = (await svc.create())["id"], (await svc.create())["id"]
    await svc.send_turn(a, "a")
    queued = await svc.send_turn(b, "b")
    assert queued["queued"]
    out = await svc.cancel_turn(b, queued["turn_id"])
    assert out["state"] == "cancelled"
    adapter.gate.set()
    await h.idle(svc)
    assert len(adapter.requests) == 1
    states = await h.store.run_async(lambda c: {r["id"]: r["state"] for r in c.execute("SELECT id, state FROM turns")})
    assert states[queued["turn_id"]] == "cancelled"


# ---- restart recovery ------------------------------------------------------------------------------
async def test_restart_marks_unfinished_turns_failed_and_keeps_partial_text(h: Harness) -> None:
    svc = h.service(FakeAdapter(h.clock))
    conv = await svc.create()
    now = epoch_ms(h.clock)

    def _seed(conn):
        for seq, state in ((1, "running"), (2, "queued"), (3, "complete")):
            conn.execute(
                "INSERT INTO turns(conversation_id, seq, state, enqueued_at) VALUES (?,?,?,?)",
                (conv["id"], seq, state, now),
            )
        _insert_message(conn, conv["id"], "assistant", "part", now, turn_id=1, status="partial")

    await h.store.run_async(_seed)
    assert svc.recover_interrupted() == 2
    rows = await h.store.run_async(lambda c: [(r["state"], r["error"]) for r in c.execute("SELECT * FROM turns ORDER BY id")])
    assert rows == [("failed", "interrupted"), ("failed", "interrupted"), ("complete", None)]
    assert [m["content"] for m in await svc.messages(conv["id"])] == ["part"]
    assert svc.recover_interrupted() == 0


# ---- delegation ------------------------------------------------------------------------------------
async def _fill(h: Harness, conv_id: int, n: int) -> list[int]:
    now = epoch_ms(h.clock)

    def _tx(conn):
        return [
            _insert_message(conn, conv_id, "user" if i % 2 == 0 else "assistant", f"msg{i}", now)["id"]
            for i in range(n)
        ]

    return await h.store.run_async(_tx)


async def test_task_gets_request_and_default_selection_of_seven_messages(h: Harness) -> None:
    svc = h.service(FakeAdapter(h.clock))
    conv = await svc.create()
    ids = await _fill(h, conv["id"], 10)
    out = await svc.delegate(conv["id"], "write the report", project_dir=str(h.proj))
    task = out["task"]
    assert task["kind"] == "chat" and task["conversation_id"] == conv["id"] and task["state"] == "queued"
    assert task["profile"] == "read-only"
    ctx = task["context"]
    assert ctx["request"] == "write the report"
    assert len(ctx["message_ids"]) == 7  # the delegating message plus the six before it
    assert ctx["message_ids"][:-1] == ids[-6:]
    assert [e["text"] for e in ctx["excerpts"]][-2:] == ["msg9", "write the report"]
    assert set(ctx) == {"request", "message_ids", "excerpts"}
    assert out["confirmation"] == f"Accepted T-{task['id']}"
    assert out["message"]["role"] == "system" and out["message"]["content"] == out["confirmation"]
    assert h.names("task_accepted")[0]["task_id"] == task["id"]


async def test_selected_message_ids_must_belong_to_the_conversation(h: Harness) -> None:
    svc = h.service(FakeAdapter(h.clock))
    one, two = (await svc.create())["id"], (await svc.create())["id"]
    mine = await _fill(h, one, 3)
    other = await _fill(h, two, 1)
    ok = await svc.delegate(one, "go", project_dir=str(h.proj), message_ids=[mine[0], mine[2]])
    assert ok["task"]["context"]["message_ids"] == [mine[0], mine[2]]
    with pytest.raises(InvalidArgument):
        await svc.delegate(one, "go", project_dir=str(h.proj), message_ids=[other[0]])


async def test_failed_commit_leaves_no_task_and_no_confirmation(h: Harness) -> None:
    svc = h.service(FakeAdapter(h.clock), tasks=FailingTasks(h.store, h.clock, h.paths))
    conv = await svc.create()
    with pytest.raises(StoreError):
        await svc.delegate(conv["id"], "x", project_dir=str(h.proj))
    assert h.names("task_accepted") == []
    assert not any("Accepted" in m["content"] for m in await svc.messages(conv["id"]))
    assert h.tasks.list() == []


async def test_rejected_task_shows_error_and_registers_nothing(h: Harness, tmp_path: Path) -> None:
    svc = h.service(FakeAdapter(h.clock))
    conv = await svc.create()
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(InvalidArgument):
        await svc.delegate(conv["id"], "x", project_dir=str(outside))
    with pytest.raises(InvalidArgument):
        await svc.delegate(conv["id"], "x")  # no project directory and no default
    assert h.tasks.list() == [] and h.names("task_accepted") == []


# ---- slash commands --------------------------------------------------------------------------------
async def test_slash_new_resume_task_tasks_status_results_quit(h: Harness) -> None:
    svc = h.service(FakeAdapter(h.clock, script=DELTAS), project_default=h.proj)
    new = await svc.command("/new Planning")
    cid = new["conversation"]["id"]
    assert new["command"] == "new" and new["conversation"]["title"] == "Planning"
    await svc.send_turn(cid, "hello")
    await h.idle(svc)
    other = (await svc.command("/new"))["conversation"]["id"]
    assert other != cid
    res = await svc.command(f"/resume C-{cid}")
    assert res["conversation"]["id"] == cid and [m["role"] for m in res["messages"]] == ["user", "assistant"]
    assert (await svc.command("/resume"))["conversation"]["id"] == cid  # latest with a thread reference

    assert (await svc.command("/tasks"))["tasks"] == []
    done = await svc.command("/task summarise the notes", conversation_id=cid)
    tid = done["task"]["id"]
    assert done["confirmation"] == f"Accepted T-{tid}"
    assert [t["id"] for t in (await svc.command("/tasks"))["tasks"]] == [tid]

    status = await svc.command("/status")
    assert status["tasks"] == {"queued": 1} and status["turns"] == {"running": 0, "queued": 0}
    assert status["unread_results"] == 0 and status["stalled_awaiting_approval"] is False

    results = await svc.command("/results")
    assert results["results"] == [] and results["unread"] == 0
    assert (await svc.command("/quit")) == {"command": "quit", "quit": True}
    assert h.tasks.get(tid)["state"] == "queued"  # /quit leaves work alone


async def test_slash_errors(h: Harness) -> None:
    svc = h.service(FakeAdapter(h.clock))
    for line, kwargs in (("/nope", {}), ("/task do it", {}), ("/task", {"conversation_id": 1}), ("/resume T-1", {})):
        with pytest.raises(ProtocolError) as ei:
            await svc.command(line, **kwargs)
        assert ei.value.code == protocol.INVALID_ARGUMENT
    with pytest.raises(ProtocolError) as ei:
        await svc.command("/resume")
    assert ei.value.code == protocol.NOT_FOUND


async def test_send_turn_without_backend_is_rejected_and_stores_nothing(h: Harness) -> None:
    svc = ConversationService(
        h.store, h.clock, h.paths, h.tasks, ResultService(h.store, h.clock), adapter_provider=lambda: None
    )
    conv = await svc.create()
    with pytest.raises(ProtocolError) as ei:
        await svc.send_turn(conv["id"], "hi")
    assert ei.value.code == protocol.UNSUPPORTED_OPERATION
    assert await svc.messages(conv["id"]) == []


async def test_chat_turn_requests_carry_the_isolation_thread_config(h: Harness) -> None:
    # Task 6.19; Property 25 chat path (Requirements 3.16, 3.2, 1.12): decision 17b-1.
    from pixie_runtime.prompts import ISOLATION_THREAD_CONFIG

    adapter = FakeAdapter(h.clock, final_text="ok")
    svc = h.service(adapter)
    conv = await svc.create()
    await svc.send_turn(conv["id"], "first")
    await h.idle(svc)
    await svc.send_turn(conv["id"], "second")  # resumed turn
    await h.idle(svc)
    assert len(adapter.requests) == 2
    for req in adapter.requests:
        assert req.thread_config == ISOLATION_THREAD_CONFIG
        assert req.thread_config["project_doc_max_bytes"] == 0
