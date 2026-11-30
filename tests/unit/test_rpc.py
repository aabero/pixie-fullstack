# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""RPC server, protocol and client (task 6.2; Requirements 10.1, 10.2, 10.5, 12.3, 20.1 to 20.4, 20.7)."""
from __future__ import annotations

import asyncio
import json
import os
import socket
import stat
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from pixie_runtime import protocol
from pixie_runtime.clock import Clock
from pixie_runtime.client import RpcError, RuntimeClient, RuntimeUnavailable, call_once
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.server import RequestContext, RpcServer
from pixie_runtime.store import CommitDeadlineExceeded, StoreError


class FakeClock(Clock):
    def __init__(self) -> None:
        self.t = 100.0

    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return self.t


@pytest.fixture
def paths(tmp_path: Path) -> RuntimePaths:
    return RuntimePaths(tmp_path / "h")


@pytest.fixture
async def server(paths: RuntimePaths) -> AsyncIterator[RpcServer]:
    srv = RpcServer(paths, FakeClock(), commit_deadline_s=10.0)
    await srv.start()
    yield srv
    await srv.stop()


async def connect(paths: RuntimePaths, client_type: str = "cli") -> RuntimeClient:
    client = RuntimeClient(client_type, paths, connect_timeout=2.0)
    await client.connect()
    return client


async def raw_lines(paths: RuntimePaths, *messages: bytes) -> list[dict[str, Any]]:
    reader, writer = await asyncio.open_unix_connection(str(paths.socket_file))
    for m in messages:
        writer.write(m)
    await writer.drain()
    out: list[dict[str, Any]] = []
    for _ in messages:
        out.append(json.loads(await asyncio.wait_for(reader.readline(), 2)))
    writer.close()
    return out


async def test_socket_and_directory_permissions(paths: RuntimePaths, server: RpcServer) -> None:
    assert stat.S_IMODE(os.stat(paths.run_dir).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(paths.socket_file).st_mode) == 0o600


async def test_stop_removes_socket(paths: RuntimePaths) -> None:
    srv = RpcServer(paths, FakeClock())
    await srv.start()
    assert paths.socket_file.exists()
    await srv.stop()
    assert not paths.socket_file.exists()


async def test_hello_then_registered_method(paths: RuntimePaths, server: RpcServer) -> None:
    seen: list[str] = []

    async def echo(ctx: RequestContext, params: dict[str, Any]) -> dict[str, Any]:
        seen.append(ctx.client_type)
        return {"echo": params}

    server.register("tasks.list", echo)
    client = await connect(paths, "chat")
    try:
        assert client.hello["protocol"] == protocol.PROTOCOL_VERSION
        assert await client.call("tasks.list", {"a": 1}) == {"echo": {"a": 1}}
        assert seen == ["chat"]
    finally:
        await client.close()


async def test_request_before_hello_is_rejected(paths: RuntimePaths, server: RpcServer) -> None:
    (reply,) = await raw_lines(paths, protocol.encode(protocol.request(1, "runtime.status")))
    assert reply["error"]["code"] == protocol.INVALID_STATE
    assert reply["error"]["data"]["current"] == "no_hello"


async def test_hello_validation(paths: RuntimePaths, server: RpcServer) -> None:
    bad_type, bad_proto = await raw_lines(
        paths,
        protocol.encode(protocol.request(1, "hello", {"client_type": "nope"})),
        protocol.encode(protocol.request(2, "hello", {"client_type": "cli", "protocol": 99})),
    )
    assert bad_type["error"]["code"] == protocol.INVALID_ARGUMENT
    assert bad_type["error"]["data"]["field"] == "client_type"
    assert bad_proto["error"]["data"]["field"] == "protocol"


async def test_malformed_frames_get_errors_and_connection_survives(paths: RuntimePaths, server: RpcServer) -> None:
    replies = await raw_lines(
        paths,
        b"not json\n",
        b"[1,2]\n",
        protocol.encode({"id": 7, "method": 5}),
        protocol.encode(protocol.request(8, "hello", {"client_type": "cli"})),
    )
    assert [r.get("error", {}).get("code") for r in replies[:3]] == [protocol.INVALID_ARGUMENT] * 3
    assert replies[2]["id"] == 7
    assert replies[3]["result"]["client_type"] == "cli"


@pytest.mark.parametrize("method", ["voice.start", "audio.play", "transcription.run", "speech.say", "Voice.x", "audio"])
async def test_voice_namespaces_unsupported_without_side_effects(
    paths: RuntimePaths, server: RpcServer, method: str
) -> None:
    calls: list[str] = []

    async def spy(ctx: RequestContext, params: dict[str, Any]) -> None:
        calls.append(ctx.method)

    server.register("tasks.create", spy, mutating=True)
    client = await connect(paths)
    try:
        with pytest.raises(RpcError) as err:
            await client.call(method, {"x": 1})
        assert err.value.code == protocol.UNSUPPORTED_OPERATION
        assert calls == []
    finally:
        await client.close()


def test_voice_methods_cannot_be_registered(paths: RuntimePaths) -> None:
    srv = RpcServer(paths, FakeClock())

    async def h(ctx: RequestContext, params: dict[str, Any]) -> None: ...

    for name in ("voice.start", "speech.say", "audio.x", "transcription.y"):
        with pytest.raises(ValueError):
            srv.register(name, h)
    srv.register("tasks.list", h)
    with pytest.raises(ValueError):
        srv.register("tasks.list", h)


async def test_unknown_method(paths: RuntimePaths, server: RpcServer) -> None:
    client = await connect(paths)
    try:
        with pytest.raises(RpcError) as err:
            await client.call("tasks.nope")
        assert err.value.code == protocol.UNSUPPORTED_OPERATION
        assert err.value.data["reason"] == "unknown_method"
    finally:
        await client.close()


async def test_handler_errors_map_to_codes(paths: RuntimePaths, server: RpcServer) -> None:
    async def not_found(ctx: RequestContext, params: dict[str, Any]) -> None:
        raise protocol.ProtocolError(protocol.NOT_FOUND, "no such task", id="x")

    async def late(ctx: RequestContext, params: dict[str, Any]) -> None:
        raise CommitDeadlineExceeded("late")

    async def store(ctx: RequestContext, params: dict[str, Any]) -> None:
        raise StoreError("boom secret-detail")

    async def crash(ctx: RequestContext, params: dict[str, Any]) -> None:
        raise KeyError("secret-detail")

    server.register("tasks.get", not_found)
    server.register("tasks.create", late, mutating=True)
    server.register("tasks.list", store)
    server.register("tasks.resume", crash)
    client = await connect(paths)
    try:
        for method, code in [
            ("tasks.get", protocol.NOT_FOUND),
            ("tasks.create", protocol.NOT_REGISTERED),
            ("tasks.list", protocol.STORE_ERROR),
            ("tasks.resume", protocol.INTERNAL_ERROR),
        ]:
            with pytest.raises(RpcError) as err:
                await client.call(method)
            assert err.value.code == code
            assert "secret-detail" not in err.value.message
    finally:
        await client.close()


async def test_mutating_methods_get_commit_deadline(paths: RuntimePaths, server: RpcServer) -> None:
    deadlines: dict[str, float | None] = {}

    async def mut(ctx: RequestContext, params: dict[str, Any]) -> None:
        deadlines["mut"] = ctx.deadline

    async def read(ctx: RequestContext, params: dict[str, Any]) -> None:
        deadlines["read"] = ctx.deadline

    server.register("tasks.create", mut, mutating=True)
    server.register("tasks.list", read)
    client = await connect(paths)
    try:
        await client.call("tasks.create")
        await client.call("tasks.list")
    finally:
        await client.close()
    assert deadlines == {"mut": 110.0, "read": None}  # FakeClock 100.0 + 10 s


async def test_unconfirmed_mutating_call_reports_not_registered(paths: RuntimePaths) -> None:
    srv = RpcServer(paths, FakeClock(), commit_deadline_s=0.05)
    await srv.start()

    async def hang(ctx: RequestContext, params: dict[str, Any]) -> None:
        await asyncio.sleep(30)

    srv.register("tasks.create", hang, mutating=True)
    client = await connect(paths)
    try:
        with pytest.raises(RpcError) as err:
            await client.call("tasks.create")
        assert err.value.code == protocol.NOT_REGISTERED
    finally:
        await client.close()
        await srv.stop()


async def test_requests_on_one_connection_run_concurrently(paths: RuntimePaths, server: RpcServer) -> None:
    gate = asyncio.Event()

    async def slow(ctx: RequestContext, params: dict[str, Any]) -> str:
        await gate.wait()
        return "done"

    async def fast(ctx: RequestContext, params: dict[str, Any]) -> str:
        return "quick"

    server.register("conversations.send_turn", slow)
    server.register("tasks.list", fast)
    client = await connect(paths)
    try:
        slow_call = asyncio.create_task(client.call("conversations.send_turn"))
        assert await client.call("tasks.list", timeout=2) == "quick"
        assert not slow_call.done()
        gate.set()
        assert await slow_call == "done"
    finally:
        await client.close()


async def test_disconnect_does_not_cancel_in_flight_handler(paths: RuntimePaths, server: RpcServer) -> None:
    gate = asyncio.Event()
    finished = asyncio.Event()

    async def slow(ctx: RequestContext, params: dict[str, Any]) -> None:
        await gate.wait()
        finished.set()

    server.register("tasks.create", slow)
    client = await connect(paths)
    call = asyncio.create_task(client.call("tasks.create"))
    await asyncio.sleep(0.05)
    await client.close()
    with pytest.raises(RuntimeUnavailable):
        await call
    gate.set()
    await asyncio.wait_for(finished.wait(), 2)


async def test_two_clients_share_handlers(paths: RuntimePaths, server: RpcServer) -> None:
    state = {"n": 0}

    async def bump(ctx: RequestContext, params: dict[str, Any]) -> int:
        state["n"] += 1
        return state["n"]

    server.register("tasks.list", bump)
    a, b = await connect(paths, "chat"), await connect(paths, "cli")
    try:
        assert await a.call("tasks.list") == 1
        assert await b.call("tasks.list") == 2
    finally:
        await a.close()
        await b.close()


async def test_push_events_reach_only_subscribers(paths: RuntimePaths, server: RpcServer) -> None:
    sub, other = await connect(paths, "chat"), await connect(paths, "cli")
    try:
        await sub.call("events.subscribe", {"events": ["task.updated"]})
        assert await server.publish("task.other", {"x": 0}) == 0
        assert await server.publish("task.updated", {"id": "t1"}) == 1
        assert await asyncio.wait_for(sub.next_event(), 2) == {"event": "task.updated", "data": {"id": "t1"}}
        await sub.call("events.unsubscribe")
        assert await server.publish("task.updated", {}) == 0
        with pytest.raises(RpcError) as err:
            await other.call("events.subscribe", {"events": "all"})
        assert err.value.data["field"] == "events"
    finally:
        await sub.close()
        await other.close()


async def test_foreign_uid_closed_and_nothing_processed(paths: RuntimePaths) -> None:
    srv = RpcServer(paths, FakeClock(), expected_uid=os.getuid() + 1)
    await srv.start()
    called: list[str] = []

    async def spy(ctx: RequestContext, params: dict[str, Any]) -> None:
        called.append(ctx.method)

    srv.register("tasks.create", spy)
    try:
        reader, writer = await asyncio.open_unix_connection(str(paths.socket_file))
        writer.write(protocol.encode(protocol.request(1, "hello", {"client_type": "cli"})))
        writer.write(protocol.encode(protocol.request(2, "tasks.create")))
        try:
            await writer.drain()
        except ConnectionError:
            pass
        try:
            assert await asyncio.wait_for(reader.read(), 1.0) == b""  # closed, no reply
        except ConnectionResetError:
            pass  # abort() closes with a reset; also a close with no reply
        assert called == []
        with pytest.raises(RuntimeUnavailable):
            await connect(paths)
    finally:
        await srv.stop()


async def test_runtime_unavailable_when_no_socket(paths: RuntimePaths) -> None:
    client = RuntimeClient("cli", paths, connect_timeout=1.0)
    with pytest.raises(RuntimeUnavailable) as err:
        await client.connect()
    assert err.value.code == protocol.RUNTIME_UNAVAILABLE


async def test_runtime_unavailable_when_server_never_answers(paths: RuntimePaths) -> None:
    paths.run_dir.mkdir(parents=True)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(paths.socket_file))
    listener.listen(1)
    try:
        client = RuntimeClient("cli", paths, connect_timeout=0.2)
        with pytest.raises(RuntimeUnavailable):
            await client.connect()
    finally:
        listener.close()


async def test_connection_loss_fails_pending_calls(paths: RuntimePaths) -> None:
    srv = RpcServer(paths, FakeClock())
    await srv.start()

    async def hang(ctx: RequestContext, params: dict[str, Any]) -> None:
        await asyncio.sleep(30)

    srv.register("tasks.list", hang)
    client = await connect(paths)
    call = asyncio.create_task(client.call("tasks.list"))
    await asyncio.sleep(0.05)
    await srv.stop()
    with pytest.raises(RuntimeUnavailable):
        await asyncio.wait_for(call, 2)
    await client.close()


def test_call_once_blocking_helper_reports_unavailable(paths: RuntimePaths) -> None:
    with pytest.raises(RuntimeUnavailable):
        call_once("cli", "runtime.status", paths=paths, connect_timeout=1.0)


async def test_output_is_redacted(paths: RuntimePaths) -> None:
    from pixie_runtime.redaction import Redactor

    srv = RpcServer(paths, FakeClock(), redactor=Redactor([("api_key", "sk-very-secret-value-123")]))
    await srv.start()

    async def leak(ctx: RequestContext, params: dict[str, Any]) -> dict[str, Any]:
        return {"text": "token sk-very-secret-value-123 here"}

    srv.register("tasks.get", leak)
    client = await connect(paths)
    try:
        result = await client.call("tasks.get")
        assert "sk-very-secret-value-123" not in json.dumps(result)
    finally:
        await client.close()
        await srv.stop()
