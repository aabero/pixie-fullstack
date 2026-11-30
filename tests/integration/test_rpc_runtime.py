# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""The RPC server attached to a real Runtime: `runtime.status` over the socket (task 6.2)."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

from pixie_runtime.client import RuntimeClient
from pixie_runtime.clock import Clock
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.runtime import Runtime
from pixie_runtime.server import attach


class FixedClock(Clock):
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return 0.0


async def test_status_over_socket_and_socket_removed_on_shutdown(tmp_path: Path) -> None:
    paths = RuntimePaths(tmp_path / "h")
    ready: list[bool] = []
    runtime = Runtime(paths, FixedClock(), notifier=lambda: ready.append(paths.socket_file.exists()))
    server = attach(runtime)
    runtime.start()
    assert ready == [True]  # socket is bound before READY=1
    assert runtime.rpc_server is server
    serving = asyncio.create_task(runtime.serve())
    try:
        client = RuntimeClient("cli", paths, connect_timeout=2.0)
        await client.connect()
        status = await client.call("runtime.status")
        assert status["instance_id"] == runtime.instance_id == client.hello["instance_id"]
        assert status["ready"] is True
        assert status["schema_version"] == status["supported_schema_version"]
        await client.close()
    finally:
        runtime.request_shutdown()
        await asyncio.wait_for(serving, 5)
        runtime.shutdown()
    assert not paths.socket_file.exists()
