# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Task_CLI core commands against a real Runtime over the socket (task 6.7; Requirements 13, 10.5)."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from pixie_runtime.cli import main
from pixie_runtime.clock import Clock
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.repo import epoch_ms
from pixie_runtime.results import insert_result
from pixie_runtime.runtime import Runtime
from pixie_runtime.rpc_tasks import attach_task_methods
from pixie_runtime.server import attach


class FixedClock(Clock):
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return 0.0


@pytest.fixture
async def served(tmp_path: Path) -> AsyncIterator[tuple[Runtime, RuntimePaths]]:
    paths = RuntimePaths(tmp_path / "h")
    runtime = Runtime(paths, FixedClock(), notifier=lambda: None)
    attach(runtime)
    attach_task_methods(runtime)
    runtime.start()
    serving = asyncio.create_task(runtime.serve())
    await asyncio.sleep(0)  # let serve() start the socket; no timing involved
    try:
        yield runtime, paths
    finally:
        runtime.request_shutdown()
        await asyncio.wait_for(serving, 5)
        runtime.shutdown()


async def cli(paths: RuntimePaths, *argv: str) -> int:
    return await asyncio.to_thread(main, list(argv), paths=paths)


async def test_empty_lists_print_no_records_and_exit_zero(served, capsys) -> None:
    _, paths = served
    for argv in (("tasks", "list"), ("results", "list"), ("results", "latest"), ("approvals", "list")):
        assert await cli(paths, *argv) == 0
        assert capsys.readouterr().out.strip() == "no records"


async def test_submit_list_show_and_results(served, tmp_path, capsys) -> None:
    runtime, paths = served
    project = tmp_path / "proj"
    project.mkdir()
    code = await cli(paths, "tasks", "submit", "summarize notes", "--project-dir", str(project), "--profile", "read-only")
    out = capsys.readouterr().out
    assert code == 0 and out.strip() == "submitted task 1"

    assert await cli(paths, "tasks", "list") == 0
    assert "queued" in capsys.readouterr().out
    assert await cli(paths, "tasks", "show", "1") == 0
    shown = capsys.readouterr().out
    assert "Task 1" in shown and "summarize notes" in shown and "task_created" in shown

    now = epoch_ms(runtime.clock)
    runtime.store.run(lambda c: insert_result(c, 1, "succeeded", now, summary="all done"))
    assert await cli(paths, "results", "latest") == 0
    assert "all done" in capsys.readouterr().out
    assert await cli(paths, "results", "show", "1") == 0
    assert "Result 1" in capsys.readouterr().out
    assert await cli(paths, "status") == 0
    assert "pending approvals: 0" in capsys.readouterr().out


async def test_not_found_and_malformed_arguments_exit_one(served, capsys) -> None:
    _, paths = served
    assert await cli(paths, "tasks", "show", "99") == 1
    assert "NOT_FOUND" in capsys.readouterr().err
    assert await cli(paths, "tasks", "show", "abc") == 1
    assert await cli(paths, "tasks", "submit", "x") == 1  # no project_dir: rejected by the Runtime
    assert "INVALID_ARGUMENT" in capsys.readouterr().err
    assert await cli(paths, "tasks", "list") == 0
    assert capsys.readouterr().out.strip() == "no records"  # nothing was persisted


def test_runtime_unavailable_exits_69_without_a_store(tmp_path, capsys) -> None:
    paths = RuntimePaths(tmp_path / "none")
    assert main(["tasks", "list"], paths=paths) == 69
    assert "unavailable" in capsys.readouterr().err
    assert not paths.store_file.exists()
