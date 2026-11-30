# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Runtime startup and shutdown (task 6.1; Requirements 7.10, 9.2, 9.3, 9.5, 4.2)."""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pixie_runtime import sdnotify
from pixie_runtime.clock import Clock
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.runtime import (
    EXIT_ALREADY_RUNNING,
    EXIT_CONFIG,
    EXIT_OK,
    AlreadyRunning,
    Runtime,
    run_runtime,
)


class FixedClock(Clock):
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return 0.0


@pytest.fixture
def paths(tmp_path: Path) -> RuntimePaths:
    return RuntimePaths(tmp_path / "home")


def make_runtime(paths: RuntimePaths, ready: list[str] | None = None) -> Runtime:
    sent = ready if ready is not None else []
    return Runtime(paths, FixedClock(), notifier=lambda: sent.append("READY=1"))


def test_start_sends_ready_after_store_and_new_instance_id(paths: RuntimePaths) -> None:
    sent: list[str] = []
    rt = make_runtime(paths, sent)
    seen: dict[str, object] = {}
    rt.add_startup_step(lambda r: seen.update(ready=list(sent), store=r.store is not None, claims=r.claims_allowed))
    rt.start()
    try:
        assert sent == ["READY=1"]
        assert seen == {"ready": [], "store": True, "claims": False}
        assert rt.claims_allowed
        assert paths.store_file.exists()
        uuid.UUID(rt.instance_id or "")
    finally:
        rt.shutdown()


def test_instance_id_differs_per_start(paths: RuntimePaths) -> None:
    ids = []
    for _ in range(2):
        rt = make_runtime(paths)
        rt.start()
        ids.append(rt.instance_id)
        rt.shutdown()
    assert ids[0] != ids[1]


def test_second_instance_is_refused_with_75_and_first_keeps_lock(paths: RuntimePaths) -> None:
    first = make_runtime(paths)
    first.start()
    try:
        second_sent: list[str] = []
        second = make_runtime(paths, second_sent)
        with pytest.raises(AlreadyRunning):
            second.start()
        assert second_sent == []
        assert run_runtime(paths, FixedClock()) == EXIT_ALREADY_RUNNING == 75
    finally:
        first.shutdown()
    # the lock is released on shutdown
    third = make_runtime(paths)
    third.start()
    third.shutdown()


def test_invalid_config_exits_78_and_releases_lock(paths: RuntimePaths) -> None:
    paths.config_dir.mkdir(parents=True)
    paths.config_file.write_text("not_a_known_key = 1\n")
    assert run_runtime(paths, FixedClock()) == EXIT_CONFIG == 78
    assert not paths.store_file.exists()
    bad = make_runtime(paths)
    with pytest.raises(Exception):
        bad.start()
    assert not bad._lock.held


def _make_store_with_version(paths: RuntimePaths, version: int) -> None:
    paths.state_dir.mkdir(parents=True)
    conn = sqlite3.connect(paths.store_file)
    conn.execute("CREATE TABLE schema_migrations(version INTEGER, name TEXT, applied_at INTEGER, checksum TEXT)")
    if version:
        conn.execute("INSERT INTO schema_migrations VALUES (?, 'x', 0, 'x')", (version,))
    conn.commit()
    conn.close()


@pytest.mark.parametrize("version", [0, 9999])
def test_pending_or_newer_schema_exits_78_and_store_is_untouched(
    paths: RuntimePaths, version: int, capsys: pytest.CaptureFixture[str]
) -> None:
    _make_store_with_version(paths, version)
    before = paths.store_file.read_bytes()
    assert run_runtime(paths, FixedClock()) == 78
    assert paths.store_file.read_bytes() == before
    err = capsys.readouterr().err
    if version == 0:
        assert "pixie migrate" in err
    else:
        assert "9999" in err


def test_sigterm_stops_claims_runs_shutdown_steps_and_exits_0(paths: RuntimePaths) -> None:
    rt = make_runtime(paths)
    order: list[str] = []
    rt.add_shutdown_step(lambda r: order.append(f"step claims_allowed={r.claims_allowed}"))
    rt.start()

    async def scenario() -> None:
        task = asyncio.create_task(rt.serve())
        await asyncio.sleep(0)  # let serve install its handlers
        assert rt.claims_allowed
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(scenario())
    assert rt.shutting_down and not rt.claims_allowed
    rt.shutdown()
    assert order == ["step claims_allowed=False"]
    assert rt.store is None and not rt._lock.held


def test_sd_notify_sends_datagram_and_ignores_missing_socket(tmp_path: Path) -> None:
    assert sdnotify.notify_ready({}) is False
    assert sdnotify.notify_ready({"NOTIFY_SOCKET": "relative"}) is False
    sock_path = tmp_path / "notify.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    try:
        server.bind(str(sock_path))
        assert sdnotify.notify_ready({"NOTIFY_SOCKET": str(sock_path)}) is True
        assert server.recv(64) == b"READY=1"
    finally:
        server.close()
    assert sdnotify.notify_ready({"NOTIFY_SOCKET": str(tmp_path / "gone.sock")}) is False


def test_run_runtime_exit_code_constants() -> None:
    assert EXIT_OK == 0
