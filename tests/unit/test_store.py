# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Store schema, pragmas, triggers and the DB thread (task 4.3)."""

from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, datetime

import pytest

from pixie_runtime.clock import Clock
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.store import CommitDeadlineExceeded, Store, StoreError

EXPECTED_TABLES = {
    "conversations", "messages", "turns", "tasks", "schedules", "occurrences",
    "schedule_proposals", "attempts", "attempt_turns", "events", "cancellation_requests",
    "approvals", "preauthorizations", "results", "deliveries", "schema_migrations",
    "runtime_state",
}  # fmt: skip


class FakeClock(Clock):
    def __init__(self) -> None:
        self.mono = 1000.0

    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return self.mono


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def store(tmp_path, monkeypatch, clock):
    monkeypatch.setenv("PIXIE_HOME", str(tmp_path / "home"))
    s = Store.open(RuntimePaths.resolve(), clock)
    yield s
    s.close()


def _task(conn, state="queued"):
    cur = conn.execute(
        "INSERT INTO tasks(kind, request, project_dir, profile, results_dir, state, timeout_s,"
        " created_at, updated_at) VALUES ('cli','r','/p','read-only','/r',?,300,1,1)",
        (state,),
    )
    return cur.lastrowid


def _attempt(conn, task_id, seq, state):
    conn.execute(
        "INSERT INTO attempts(task_id, seq, instance_id, state) VALUES (?,?,?,?)",
        (task_id, seq, "i", state),
    )


def test_store_lives_under_runtime_home(store, tmp_path):
    assert store.path == tmp_path / "home" / "state" / "pixie.db"
    assert store.path.exists()


def test_pragmas(store):
    def read(conn):
        return {
            "journal_mode": conn.execute("PRAGMA journal_mode").fetchone()[0],
            "synchronous": conn.execute("PRAGMA synchronous").fetchone()[0],
            "foreign_keys": conn.execute("PRAGMA foreign_keys").fetchone()[0],
        }

    # synchronous=2 is FULL
    assert store.run(read) == {"journal_mode": "wal", "synchronous": 2, "foreign_keys": 1}


def test_all_tables_exist_and_migration_recorded(store):
    def read(conn):
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations")]
        return names, versions

    names, versions = store.run(read)
    assert EXPECTED_TABLES <= names
    assert versions == [1]


def test_runs_on_one_dedicated_thread(store):
    idents = {store.run(lambda c: threading.get_ident()) for _ in range(3)}
    assert idents == {store.thread_ident}
    assert store.thread_ident != threading.get_ident()


def test_second_active_attempt_rejected(store):
    def setup(conn):
        t1, t2 = _task(conn), _task(conn)
        _attempt(conn, t1, 1, "running")
        return t1, t2

    t1, t2 = store.run(setup)
    for task_id, seq in ((t1, 2), (t2, 1)):
        with pytest.raises(StoreError, match="UNIQUE"):
            store.run(lambda c, t=task_id, s=seq: _attempt(c, t, s, "claimed"))

    def finish_and_retry(conn):
        conn.execute("UPDATE attempts SET state='finished', outcome='succeeded'")
        _attempt(conn, t2, 1, "claimed")

    store.run(finish_and_retry)


@pytest.mark.parametrize("terminal", ["succeeded", "failed", "cancelled"])
def test_terminal_task_state_cannot_change(store, terminal):
    tid = store.run(lambda c: _task(c, terminal))
    with pytest.raises(StoreError, match="terminal"):
        store.run(lambda c: c.execute("UPDATE tasks SET state='queued' WHERE id=?", (tid,)))
    # Non-state updates on a terminal task remain allowed.
    store.run(lambda c: c.execute("UPDATE tasks SET persistence_error='x' WHERE id=?", (tid,)))


def test_non_terminal_task_can_change(store):
    tid = store.run(lambda c: _task(c, "queued"))
    store.run(lambda c: c.execute("UPDATE tasks SET state='running' WHERE id=?", (tid,)))


def test_events_are_append_only(store):
    eid = store.run(
        lambda c: c.execute("INSERT INTO events(ts, type) VALUES (1,'task_created')").lastrowid
    )
    with pytest.raises(StoreError, match="append-only"):
        store.run(lambda c: c.execute("UPDATE events SET type='x' WHERE id=?", (eid,)))
    with pytest.raises(StoreError, match="append-only"):
        store.run(lambda c: c.execute("DELETE FROM events WHERE id=?", (eid,)))


def test_chat_task_requires_conversation(store):
    with pytest.raises(StoreError):
        store.run(
            lambda c: c.execute(
                "INSERT INTO tasks(kind, request, project_dir, profile, results_dir, state,"
                " timeout_s, created_at, updated_at)"
                " VALUES ('chat','r','/p','read-only','/r','queued',300,1,1)"
            )
        )


def test_foreign_keys_enforced(store):
    with pytest.raises(StoreError, match="FOREIGN KEY"):
        store.run(lambda c: _attempt(c, 999, 1, "finished"))


def test_commit_before_deadline_persists(store, clock):
    deadline = store.deadline_from_now(10)
    store.run(lambda c: c.execute("INSERT INTO runtime_state(key,value) VALUES ('k','v')"), deadline)
    assert store.run(lambda c: c.execute("SELECT value FROM runtime_state WHERE key='k'").fetchone()[0]) == "v"


def test_commit_after_deadline_rolls_back(store, clock):
    deadline = store.deadline_from_now(10)

    def slow_insert(conn):
        conn.execute("INSERT INTO runtime_state(key,value) VALUES ('late','v')")
        clock.mono += 11  # the deadline passes while the work runs

    with pytest.raises(CommitDeadlineExceeded):
        store.run(slow_insert, deadline)
    assert store.run(lambda c: c.execute("SELECT count(*) FROM runtime_state WHERE key='late'").fetchone()[0]) == 0
    # The thread keeps serving work after a rollback.
    store.run(lambda c: c.execute("INSERT INTO runtime_state(key,value) VALUES ('ok','v')"))


def test_failed_job_rolls_back_whole_transaction(store):
    def boom(conn):
        conn.execute("INSERT INTO runtime_state(key,value) VALUES ('a','1')")
        conn.execute("INSERT INTO runtime_state(key,value) VALUES ('a','2')")

    with pytest.raises(StoreError):
        store.run(boom)
    assert store.run(lambda c: c.execute("SELECT count(*) FROM runtime_state WHERE key='a'").fetchone()[0]) == 0


def test_closed_store_rejects_work(store):
    store.close()
    with pytest.raises(StoreError):
        store.submit(lambda c: None)


def test_sqlite_error_type_is_wrapped(store):
    with pytest.raises(StoreError) as info:
        store.run(lambda c: c.execute("SELECT * FROM no_such_table"))
    assert isinstance(info.value.__cause__, sqlite3.Error)
