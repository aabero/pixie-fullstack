# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Property 28: Conversation turn ordering and client detachment (task 6.12).

Validates: Requirements 10.4, 11.8, 13.3, 20.4.
"""
from __future__ import annotations

import asyncio
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from pixie_runtime.adapter import base
from pixie_runtime.adapter.fake import Emit, FakeAdapter
from pixie_runtime.client import RpcError, RuntimeClient
from pixie_runtime.clock import Clock
from pixie_runtime.conversations import ConversationService, attach_conversations
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.results import ResultService
from pixie_runtime.runtime import Runtime
from pixie_runtime.rpc_tasks import attach_task_methods
from pixie_runtime.server import attach
from pixie_runtime.store import Store
from pixie_runtime.tasks import TaskDefaults, TaskService


class FixedClock(Clock):
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return 0.0


async def _settle(svc: ConversationService) -> None:
    """Let every accepted turn finish. Only yields to the loop; no timing."""
    for _ in range(100_000):
        if not svc._running and not svc._waiting:
            return
        runners = [a.task for a in svc._running.values() if a.task is not None]
        if runners:
            await asyncio.gather(*runners, return_exceptions=True)
        await asyncio.sleep(0)
    raise AssertionError("turns did not finish")


# ---- ordering (10.4 lane, 11.8) ---------------------------------------------------------------
async def _drive_ordering(root: Path, arrivals: list[int], max_turns: int, gaps: list[int]) -> None:
    paths = RuntimePaths(root / "home")
    clock = FixedClock()
    store = Store.open(paths, clock)
    log: list[tuple[str, int, int]] = []  # (event, conversation_id, turn_id) in publication order

    async def publish(name: str, data: Any) -> None:
        if name in ("turn_started", "turn_finished"):
            log.append((name, data["conversation_id"], data["turn_id"]))

    adapter = FakeAdapter(
        clock,
        script=(Emit(base.MESSAGE_DELTA, {"delta": "a"}), Emit(base.MESSAGE_DELTA, {"delta": "b"})),
        final_text="ab",
    )
    svc = ConversationService(
        store, clock, paths,
        TaskService(store, clock, paths, TaskDefaults(allowed_roots=())),
        ResultService(store, clock),
        adapter_provider=lambda: adapter, publish=publish, max_concurrent_turns=max_turns,
    )  # fmt: skip
    try:
        convs = [(await svc.create())["id"] for _ in range(3)]
        arrival: dict[int, list[int]] = {c: [] for c in convs}
        for i, which in enumerate(arrivals):
            cid = convs[which]
            out = await svc.send_turn(cid, f"message {i}")
            arrival[cid].append(out["turn_id"])
            for _ in range(gaps[i % len(gaps)]):
                await asyncio.sleep(0)  # the lane makes progress between arrivals
        await _settle(svc)

        started = [(c, t) for n, c, t in log if n == "turn_started"]
        finished = [(c, t) for n, c, t in log if n == "turn_finished"]
        assert len(started) == len(finished) == len(arrivals)
        for cid, turns in arrival.items():
            # Turns of one Conversation start in arrival order.
            assert [t for c, t in started if c == cid] == turns
            # ...and never overlap: each turn finishes before the next one of that Conversation starts.
            events = [(n, t) for n, c, t in log if c == cid]
            assert events == [(n, t) for t in turns for n in ("turn_started", "turn_finished")]
        # The lane never exceeds its concurrency bound.
        running = 0
        for n, _c, _t in log:
            running += 1 if n == "turn_started" else -1
            assert 0 <= running <= max_turns
        # Stored state agrees: every turn complete, with seq in arrival order per Conversation.
        rows = store.run(lambda c: [dict(r) for r in c.execute("SELECT id, conversation_id, seq, state FROM turns")])
        assert {r["state"] for r in rows} == {"complete"}
        for cid, turns in arrival.items():
            by_seq = sorted((r for r in rows if r["conversation_id"] == cid), key=lambda r: r["seq"])
            assert [r["id"] for r in by_seq] == turns
    finally:
        await svc.close()


@settings(max_examples=100, deadline=None)
@given(
    arrivals=st.lists(st.integers(min_value=0, max_value=2), min_size=1, max_size=12),
    max_turns=st.integers(min_value=1, max_value=3),
    gaps=st.lists(st.integers(min_value=0, max_value=3), min_size=1, max_size=4),
)
def test_turns_within_a_conversation_start_in_arrival_order_and_never_overlap(
    arrivals: list[int], max_turns: int, gaps: list[int]
) -> None:
    # Feature: pixie-phase0-runtime, Property 28: Conversation turn ordering and client detachment
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(_drive_ordering(Path(tmp), arrivals, max_turns, gaps))


# ---- client detachment (10.4, 13.3, 20.4) -----------------------------------------------------
async def _queries(client: RuntimeClient, conv_ids: list[int]) -> dict[str, Any]:
    out: dict[str, Any] = {"tasks": await client.call("tasks.list", {"limit": 1000})}
    out["details"] = [await client.call("tasks.get", {"task_id": t["id"]}) for t in out["tasks"]]
    out["conversations"] = await client.call("conversations.list", {})
    out["messages"] = [await client.call("conversations.messages", {"conversation_id": c}) for c in conv_ids]
    return out


async def _drive_detach(root: Path, n_before: int, n_turns: int, yields: int, abrupt: str) -> None:
    paths = RuntimePaths(root / "home")
    paths.default_agent_instructions.parent.mkdir(parents=True)
    paths.default_agent_instructions.write_text("You are Pixie.\n")
    proj = root / "proj"
    proj.mkdir()
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    paths.config_file.write_text(f'[projects]\nallowed_roots = ["{proj}"]\n')
    clock = FixedClock()
    adapter = FakeAdapter(clock, script=(Emit(base.MESSAGE_DELTA, {"delta": "ok"}),), final_text="ok")
    runtime = Runtime(paths, clock, notifier=lambda: None)
    attach(runtime)
    attach_task_methods(runtime)
    attach_conversations(runtime, adapter)
    runtime.start()
    serving = asyncio.create_task(runtime.serve())
    a = RuntimeClient("cli", paths, connect_timeout=2.0)
    b = RuntimeClient("chat", paths, connect_timeout=2.0)
    a_open = True
    try:
        await a.connect()
        await b.connect()
        server = runtime.rpc_server
        svc = runtime.conversations  # type: ignore[attr-defined]

        accepted = []
        for i in range(n_before):
            accepted.append((await a.call("tasks.submit", {"request": f"job {i}", "project_dir": str(proj), "profile": "read-only"}))["id"])
        conv = (await a.call("conversations.create", {}))["conversation"]["id"]
        turn_ids = []
        for i in range(n_turns):
            sent = await a.call("conversations.send_turn", {"conversation_id": conv, "text": f"hi {i}"})
            turn_ids.append(sent["turn_id"])

        await _settle(svc)  # identical queries need a quiescent Store; turns may otherwise advance between them
        # Two clients connected at once see identical data for identical queries (13.3, 20.4).
        qa, qb = await _queries(a, [conv]), await _queries(b, [conv])
        assert qa == qb
        before = {d["id"]: d["state"] for d in qa["details"]}
        assert set(before) == set(accepted)

        # Client A drops at an arbitrary point, with one more request possibly in flight.
        inflight = None
        if abrupt == "task":
            inflight = asyncio.ensure_future(
                a.call("tasks.submit", {"request": "late job", "project_dir": str(proj), "profile": "read-only"})
            )
        elif abrupt == "turn":
            inflight = asyncio.ensure_future(
                a.call("conversations.send_turn", {"conversation_id": conv, "text": "late"})
            )
        for _ in range(yields):
            await asyncio.sleep(0)
        await a.close()
        a_open = False
        if inflight is not None:
            try:
                await inflight
            except RpcError:
                pass  # the response was dropped with the connection; the work is unaffected
        await asyncio.gather(*list(server._tasks), return_exceptions=True)  # handlers keep running
        await _settle(svc)

        after = await _queries(b, [conv])
        by_id = {d["id"]: d for d in after["details"]}
        for tid, state in before.items():
            assert by_id[tid]["state"] == state  # accepted Tasks keep their State
            old = next(d for d in qa["details"] if d["id"] == tid)
            assert by_id[tid]["request"] == old["request"]
            assert by_id[tid]["events"][: len(old["events"])] == old["events"]  # recorded progress kept
        extra = set(by_id) - set(before)
        assert len(extra) <= (1 if abrupt == "task" else 0)
        assert all(by_id[t]["state"] == "queued" for t in extra)  # a late commit is whole, never half
        msgs = after["messages"][0]["messages"]
        assert [m["content"] for m in msgs if m["role"] == "user"][:n_turns] == [f"hi {i}" for i in range(n_turns)]
        # Every accepted turn ran to its end although the client that sent it is gone.
        states = runtime.store.run(
            lambda c: [r["state"] for r in c.execute("SELECT state FROM turns ORDER BY id")]
        )
        assert set(states) <= {"complete"}
        assert len(states) in (n_turns, n_turns + (1 if abrupt == "turn" else 0))
        assert len([m for m in msgs if m["role"] == "assistant"]) == len(states)
    finally:
        if a_open:
            await a.close()
        await b.close()
        runtime.request_shutdown()
        await asyncio.wait_for(serving, 5)
        runtime.shutdown()


@settings(max_examples=100, deadline=None)
@given(
    n_before=st.integers(min_value=0, max_value=3),
    n_turns=st.integers(min_value=0, max_value=2),
    yields=st.integers(min_value=0, max_value=6),
    abrupt=st.sampled_from(["none", "task", "turn"]),
)
def test_accepted_work_survives_client_disconnect_and_clients_agree(
    n_before: int, n_turns: int, yields: int, abrupt: str
) -> None:
    # Feature: pixie-phase0-runtime, Property 28: Conversation turn ordering and client detachment
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(_drive_detach(Path(tmp), n_before, n_turns, yields, abrupt))

