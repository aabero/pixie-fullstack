# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Property 16: Chat-to-task registration integrity (task 6.11)."""
from __future__ import annotations

import asyncio
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from pixie_runtime import protocol
from pixie_runtime.adapter import base
from pixie_runtime.adapter.fake import Emit, FakeAdapter
from pixie_runtime.clock import Clock
from pixie_runtime.conversations import ConversationService
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.protocol import ProtocolError
from pixie_runtime.results import ResultService
from pixie_runtime.store import Store, StoreError
from pixie_runtime.tasks import InvalidArgument, TaskDefaults, TaskService


class FixedClock(Clock):
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return 0.0


class SwitchableTasks(TaskService):
    """Fails the commit (nothing is written) while `fail` is set."""

    fail = False

    def create(self, **kwargs: Any) -> dict[str, Any]:
        if self.fail:
            raise StoreError("injected commit failure")
        return super().create(**kwargs)


# The model claims a registration that never happened; it must not create any record.
CLAIM = "Accepted T-999. Schedule S-1 registered."
_ACCEPTED = re.compile(r"Accepted T-(\d+)")

_intent = st.tuples(
    st.sampled_from(
        ["valid", "empty", "bad_dir", "bad_profile", "ambiguous_chat", "schedule_cmd", "model_claim", "task_cmd"]
    ),
    st.booleans(),  # inject a commit failure for this intent
    st.integers(min_value=0, max_value=1),  # which Conversation
)


async def _drive(root: Path, intents: list[tuple[str, bool, int]]) -> None:
    proj = root / "proj"
    outside = root / "outside"
    proj.mkdir()
    outside.mkdir()
    paths = RuntimePaths(root / "home")
    clock = FixedClock()
    store = Store.open(paths, clock)
    events: list[tuple[str, Any]] = []

    async def publish(name: str, data: Any) -> None:
        events.append((name, data))

    tasks = SwitchableTasks(store, clock, paths, TaskDefaults(allowed_roots=(proj,)))
    adapter = FakeAdapter(clock, script=(Emit(base.MESSAGE_DELTA, {"delta": CLAIM}),))
    svc = ConversationService(
        store, clock, paths, tasks, ResultService(store, clock),
        adapter_provider=lambda: adapter, publish=publish,
    )  # fmt: skip
    try:
        convs = [(await svc.create())["id"] for _ in range(2)]
        expected_created = 0
        for kind, inject, which in intents:
            cid = convs[which]
            tasks.fail = inject
            before = len(tasks.list(limit=1000))
            confirmations = len(events)
            if kind in ("valid", "task_cmd"):
                try:
                    if kind == "valid":
                        out = await svc.delegate(cid, "do work", project_dir=str(proj))
                    else:
                        out = await svc.command(f'/task --project "{proj}" do work', conversation_id=cid)
                except StoreError:
                    assert inject
                    assert not [n for n, _ in events[confirmations:] if n == "task_accepted"]
                else:
                    assert not inject
                    expected_created += 1
                    assert out["confirmation"] == f"Accepted T-{out['task']['id']}"
                    assert out["task"]["conversation_id"] == cid
            elif kind in ("empty", "bad_dir", "bad_profile"):
                kwargs: dict[str, Any] = {"project_dir": str(proj)}
                request = "do work"
                if kind == "empty":
                    request = "   "
                elif kind == "bad_dir":
                    kwargs["project_dir"] = str(outside)
                else:
                    kwargs["profile"] = "no-such-profile"
                try:
                    await svc.delegate(cid, request, **kwargs)
                except (InvalidArgument, StoreError):
                    pass
                else:
                    raise AssertionError("invalid delegation was accepted")
            elif kind == "schedule_cmd":
                try:
                    await svc.command("/schedule every day at some point", conversation_id=cid)
                except ProtocolError as exc:
                    assert exc.code == protocol.INVALID_ARGUMENT
            else:  # ambiguous_chat and model_claim: ordinary turns, the reply text is only text
                text = "remind me about it sometime" if kind == "ambiguous_chat" else "please register a task"
                await svc.send_turn(cid, text)
                for _ in range(200):
                    if not svc._running and not svc._waiting:
                        break
                    await asyncio.gather(*[a.task for a in svc._running.values() if a.task is not None])
                    await asyncio.sleep(0)
            if kind not in ("valid", "task_cmd") or inject:
                assert len(tasks.list(limit=1000)) == before

        # Final invariants against committed state.
        committed = {t["id"]: t for t in tasks.list(limit=1000)}
        assert len(committed) == expected_created
        assert store.run(lambda c: c.execute("SELECT COUNT(*) FROM schedules").fetchone()[0]) == 0
        assert store.run(lambda c: c.execute("SELECT COUNT(*) FROM schedule_proposals").fetchone()[0]) == 0
        rows = store.run(lambda c: [dict(r) for r in c.execute("SELECT id, conversation_id, kind FROM tasks")])
        for r in rows:
            assert r["conversation_id"] in convs and r["kind"] == "chat"

        def acceptance_messages(conn: Any) -> list[str]:
            return [r["content"] for r in conn.execute("SELECT content FROM messages WHERE role = 'system'")]

        shown = [int(m.group(1)) for text in store.run(acceptance_messages) if (m := _ACCEPTED.search(text))]
        pushed = [d["task_id"] for n, d in events if n == "task_accepted"]
        assert sorted(shown) == sorted(committed) == sorted(pushed)
        for _, data in ((n, d) for n, d in events if n == "task_accepted"):
            assert data["text"] == f"Accepted T-{data['task_id']}"
    finally:
        await svc.close()
        store.close()


# Feature: pixie-phase0-runtime, Property 16: Chat-to-task registration integrity
# **Validates: Requirements 12.1, 12.2, 12.3, 12.4, 12.6, 12.7, 12.8, 13.4**
@settings(max_examples=100, deadline=None)
@given(intents=st.lists(_intent, min_size=1, max_size=8))
def test_chat_to_task_registration_integrity(intents: list[tuple[str, bool, int]]) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(_drive(Path(tmp), intents))
