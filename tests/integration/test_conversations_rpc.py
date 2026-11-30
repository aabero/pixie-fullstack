# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Conversation RPC methods over the socket with the fake adapter (task 6.6).

Validates: Requirements 11.1, 11.3, 11.4, 12.1, 12.2, 12.4, 12.7.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pixie_runtime import protocol
from pixie_runtime.adapter import base
from pixie_runtime.adapter.fake import Emit, FakeAdapter
from pixie_runtime.client import RpcError, RuntimeClient
from pixie_runtime.clock import Clock
from pixie_runtime.conversations import attach_conversations
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.runtime import Runtime
from pixie_runtime.server import attach


class FixedClock(Clock):
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return 0.0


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
    attach_conversations(runtime, adapter)
    runtime.start()
    serving = asyncio.create_task(runtime.serve())
    client = RuntimeClient("chat", paths, connect_timeout=2.0)
    await client.connect()
    await client.call("events.subscribe", {"events": []})
    yield runtime, client, adapter, proj
    await client.close()
    runtime.request_shutdown()
    await asyncio.wait_for(serving, 5)
    runtime.shutdown()


async def _event(client: RuntimeClient, name: str) -> dict:
    while True:
        ev = await asyncio.wait_for(client.next_event(), 5)
        assert ev is not None
        if ev["event"] == name:
            return ev["data"]


async def test_chat_turn_streams_over_the_socket_and_reply_is_stored(served) -> None:
    _runtime, client, adapter, _proj = served
    conv = (await client.call("conversations.create", {"title": "t"}))["conversation"]
    assert conv["display_id"] == f"C-{conv['id']}"
    sent = await client.call("conversations.send_turn", {"conversation_id": conv["id"], "text": "hello"})
    assert sent["queued"] is False
    first = await _event(client, "message_delta")
    assert first["delta"] == "Hi "
    fin = await _event(client, "turn_finished")
    assert fin["state"] == "complete"
    msgs = (await client.call("conversations.messages", {"conversation_id": conv["id"]}))["messages"]
    assert [(m["role"], m["content"]) for m in msgs] == [("user", "hello"), ("assistant", "Hi there")]
    assert adapter.requests[0].instructions.strip() == "You are Pixie."  # Agent_Instructions read fresh, explicit


async def test_task_command_returns_identifier_only_after_commit(served) -> None:
    runtime, client, _adapter, proj = served
    conv = (await client.call("conversations.create"))["conversation"]
    out = await client.call(
        "conversations.command", {"conversation_id": conv["id"], "line": f"/task --project {proj} look at the logs"}
    )
    tid = out["task"]["id"]
    assert out["confirmation"] == f"Accepted T-{tid}"
    accepted = await _event(client, "task_accepted")
    assert accepted["task_id"] == tid
    row = await runtime.store.run_async(lambda c: c.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone())
    assert (row["state"], row["conversation_id"], row["kind"]) == ("queued", conv["id"], "chat")


async def test_errors_map_to_protocol_codes_and_slash_commands_need_no_backend(served) -> None:
    _runtime, client, _adapter, _proj = served
    with pytest.raises(RpcError) as ei:
        await client.call("conversations.send_turn", {"conversation_id": 999, "text": "x"})
    assert ei.value.code == protocol.NOT_FOUND
    with pytest.raises(RpcError) as ei:
        await client.call("conversations.send_turn", {"text": "x"})
    assert ei.value.code == protocol.INVALID_ARGUMENT and ei.value.data["field"] == "conversation_id"
    with pytest.raises(RpcError) as ei:
        await client.call("conversations.command", {"line": "/bogus"})
    assert ei.value.code == protocol.INVALID_ARGUMENT
    assert (await client.call("conversations.command", {"line": "/quit"}))["quit"] is True
