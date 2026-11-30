# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Task, result and unread-result services (task 6.3)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pixie_runtime.clock import Clock
from pixie_runtime.lifecycle import InvalidState, TerminalState
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.repo import epoch_ms, transition_task
from pixie_runtime.results import (
    MAX_RESULT_FILE_BYTES,
    ResultService,
    insert_result,
    write_result_file,
)
from pixie_runtime.store import Store
from pixie_runtime.tasks import InvalidArgument, NotFound, TaskDefaults, TaskService


class TickClock(Clock):
    def __init__(self) -> None:
        self.t = datetime(2026, 1, 1, tzinfo=UTC)

    def now(self) -> datetime:
        return self.t

    def monotonic(self) -> float:
        return 0.0

    def tick(self) -> None:
        self.t += timedelta(seconds=1)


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


@pytest.fixture
def tasks(store: Store, clock: TickClock, paths: RuntimePaths, proj: Path) -> TaskService:
    return TaskService(store, clock, paths, TaskDefaults(allowed_roots=(proj,)))


@pytest.fixture
def results(store: Store, clock: TickClock) -> ResultService:
    return ResultService(store, clock)


def _count(store: Store, table: str) -> int:
    return store.run(lambda c: c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def _conversation(store: Store) -> int:
    return store.run(
        lambda c: c.execute(
            "INSERT INTO conversations(created_at, last_active_at) VALUES (1,1)"
        ).lastrowid
    )


def test_create_assigns_results_location_and_defaults(tasks, paths, proj) -> None:
    t = tasks.create(request="summarize", project_dir=str(proj), profile="read-only")
    assert t["state"] == "queued"
    assert t["results_dir"] == str(paths.results_location(str(t["id"])))
    assert t["project_dir"] == str(proj.resolve())
    assert (t["timeout_s"], t["max_retries"], t["kind"]) == (300, 3, "cli")


@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"project_dir": None, "profile": "read-only"}, "project_dir"),
        ({"project_dir": "relative/dir", "profile": "read-only"}, "project_dir"),
        ({"project_dir": "/nonexistent-pixie-dir", "profile": "read-only"}, "project_dir"),
        ({"project_dir": "PROJ", "profile": None}, "profile"),
        ({"project_dir": "PROJ", "profile": "root"}, "profile"),
        ({"project_dir": "PROJ", "profile": "read-only", "timeout_s": 0}, "timeout_s"),
        ({"project_dir": "PROJ", "profile": "read-only", "kind": "chat"}, "conversation_id"),
        ({"project_dir": "PROJ", "profile": "read-only", "conversation_id": 999}, "conversation_id"),
    ],
)
def test_rejection_names_field_and_persists_nothing(tasks, store, proj, kwargs, field) -> None:
    kwargs = {k: (str(proj) if v == "PROJ" else v) for k, v in kwargs.items()}
    with pytest.raises(InvalidArgument) as err:
        tasks.create(request="x", **kwargs)
    assert err.value.field == field
    assert _count(store, "tasks") == 0
    assert _count(store, "events") == 0


def test_chat_task_records_conversation_and_checks_allowed_roots(tasks, store, proj, tmp_path) -> None:
    conv = _conversation(store)
    t = tasks.create(request="x", project_dir=str(proj), profile="read-only", kind="chat", conversation_id=conv)
    assert t["conversation_id"] == conv
    outside = tmp_path / "other"
    outside.mkdir()
    with pytest.raises(InvalidArgument):
        tasks.create(request="x", project_dir=str(outside), profile="read-only", kind="chat", conversation_id=conv)
    assert _count(store, "tasks") == 1


def test_symlink_escaping_allowed_root_rejected_for_chat(tasks, store, proj, tmp_path) -> None:
    outside = tmp_path / "secret"
    outside.mkdir()
    link = proj / "link"
    link.symlink_to(outside)
    conv = _conversation(store)
    with pytest.raises(InvalidArgument):
        tasks.create(request="x", project_dir=str(link), profile="read-only", kind="chat", conversation_id=conv)


def test_list_newest_first_filter_and_empty(tasks, proj) -> None:
    assert tasks.list() == []
    a = tasks.create(request="a", project_dir=str(proj), profile="read-only")
    b = tasks.create(request="b", project_dir=str(proj), profile="workspace-write")
    assert [t["id"] for t in tasks.list()] == [b["id"], a["id"]]
    assert tasks.list(states=["running"]) == []
    with pytest.raises(InvalidArgument):
        tasks.list(states=["bogus"])


def test_get_unknown_is_not_found(tasks) -> None:
    with pytest.raises(NotFound):
        tasks.get(42)


def test_resume_only_from_blocked(tasks, store, clock, proj) -> None:
    t = tasks.create(request="a", project_dir=str(proj), profile="read-only")
    with pytest.raises(InvalidState) as err:
        tasks.resume(t["id"])
    assert err.value.current == "queued"
    transition_task(store, clock, t["id"], "running")
    transition_task(store, clock, t["id"], "blocked")
    assert tasks.resume(t["id"])["state"] == "queued"
    transition_task(store, clock, t["id"], "cancelled")
    with pytest.raises(TerminalState):
        tasks.resume(t["id"])
    with pytest.raises(NotFound):
        tasks.resume(999)


def _finish(store, clock, tasks, proj, status="succeeded"):
    t = tasks.create(request="a", project_dir=str(proj), profile="read-only")
    clock.tick()
    now = epoch_ms(clock)
    rid = store.run(lambda c: insert_result(c, t["id"], status, now, summary="s"))
    return t, rid


def test_results_newest_first_and_unread_flow(tasks, results, store, clock, proj) -> None:
    assert results.list() == [] and results.unread_count() == 0
    _, r1 = _finish(store, clock, tasks, proj)
    _, r2 = _finish(store, clock, tasks, proj)
    assert [r["id"] for r in results.list()] == [r2, r1]
    assert results.unread_count() == 2
    results.get(r1)  # viewing through get does not mark read
    assert results.unread_count() == 2
    first = results.mark_read(r1)["read_at"]
    clock.tick()
    assert results.mark_read(r1)["read_at"] == first
    assert results.unread_count() == 1
    assert [r["id"] for r in results.list(unread_only=True)] == [r2]
    with pytest.raises(NotFound):
        results.mark_read(999)


def test_result_get_by_task_and_delivery_status(tasks, results, store, clock, proj) -> None:
    t, rid = _finish(store, clock, tasks, proj)
    store.run(
        lambda c: c.execute(
            "INSERT INTO deliveries(result_id, channel, status, last_error) VALUES (?,?,?,?)",
            (rid, "desktop", "failed", "no session"),
        )
    )
    got = results.get(task_id=t["id"])
    assert got["id"] == rid and got["deliveries"][0]["status"] == "failed"
    with pytest.raises(InvalidArgument):
        results.get()


def test_write_result_file(tmp_path) -> None:
    p = write_result_file(tmp_path / "res" / "1", "héllo")
    assert p.name == "result.md" and p.read_text(encoding="utf-8") == "héllo"
    assert not list(p.parent.glob("*.tmp"))
    big = write_result_file(tmp_path / "res" / "2", "é" * MAX_RESULT_FILE_BYTES)
    assert big.stat().st_size <= MAX_RESULT_FILE_BYTES
    big.read_bytes().decode("utf-8")
