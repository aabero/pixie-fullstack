# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Property 2: Transition atomicity (task 4.7)."""
from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from pixie_runtime.clock import Clock
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.repo import apply_transition
from pixie_runtime.store import CommitDeadlineExceeded, Store

# Requirement 5.13, written out independently of the module under test.
PERMITTED = [
    (src, dst)
    for src, dsts in {
        "queued": ["running", "cancelled"],
        "running": ["awaiting_approval", "succeeded", "failed", "blocked", "queued", "cancelled"],
        "awaiting_approval": ["running", "queued", "failed", "succeeded", "blocked", "cancelled"],
        "blocked": ["queued", "failed", "cancelled"],
    }.items()
    for dst in dsts
]


class FakeClock(Clock):
    def __init__(self) -> None:
        self.mono = 1000.0

    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return self.mono


class Injected(Exception):
    """The single injected failure."""


class FailingConn:
    """Wraps the DB connection and raises once, before or after the n-th statement."""

    def __init__(self, conn, index: int, after: bool) -> None:
        self._conn = conn
        self._index = index
        self._after = after
        self._seen = 0

    def execute(self, sql, params=()):
        i = self._seen
        self._seen += 1
        if i == self._index and not self._after:
            raise Injected(f"before statement {i}")
        cur = self._conn.execute(sql, params)
        if i == self._index and self._after:
            raise Injected(f"after statement {i}")
        return cur


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("PIXIE_HOME", str(tmp_path / "home"))
    clock = FakeClock()
    s = Store.open(RuntimePaths.resolve(), clock)
    s.clock = clock
    yield s
    s.close()


def _new_task(store, state: str) -> int:
    def fn(conn):
        return conn.execute(
            "INSERT INTO tasks(kind, request, project_dir, profile, results_dir, state, timeout_s,"
            " created_at, updated_at) VALUES ('cli','r','/p','read-only','/r',?,300,1,1)",
            (state,),
        ).lastrowid

    return store.run(fn)


def _snapshot(store, task_id):
    def fn(conn):
        t = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        ev = conn.execute(
            "SELECT type, payload_json FROM events WHERE task_id=? ORDER BY id", (task_id,)
        ).fetchall()
        return tuple(t), [tuple(e) for e in ev]

    return store.run(fn)


def _state_of(row_tuple, store):
    cols = [r["name"] for r in store.run(lambda c: c.execute("PRAGMA table_info(tasks)").fetchall())]
    return row_tuple[cols.index("state")]


# Statements issued by apply_transition: SELECT, UPDATE, INSERT. A fourth point is the commit itself.
STATEMENT_COUNT = 3


# Feature: pixie-phase0-runtime, Property 2: Transition atomicity
# **Validates: Requirements 4.4**
@settings(
    max_examples=200,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    pair=st.sampled_from(PERMITTED),
    point=st.integers(min_value=0, max_value=STATEMENT_COUNT),
    after=st.booleans(),
    with_error=st.booleans(),
)
def test_transition_atomicity(store, pair, point, after, with_error):
    src, dst = pair
    tid = _new_task(store, src)
    before = _snapshot(store, tid)
    kwargs = {"error_category": "boom", "error_message": "m"} if with_error else {}

    if point == STATEMENT_COUNT:
        # Failure at commit time: the commit deadline has already passed.
        with pytest.raises(CommitDeadlineExceeded):
            store.run(
                lambda conn: apply_transition(conn, tid, dst, 5, **kwargs),
                deadline=store.clock.monotonic() - 1,
            )
    else:
        with pytest.raises(Injected):
            store.run(lambda conn: apply_transition(FailingConn(conn, point, after), tid, dst, 5, **kwargs))

    # Neither the new State nor its Event is persisted.
    assert _snapshot(store, tid) == before
    assert _state_of(before[0], store) == src

    # The Store stays usable, and the same transition then persists both together.
    apply_ok = store.run(lambda conn: apply_transition(conn, tid, dst, 5, **kwargs))
    row, events = _snapshot(store, tid)
    assert _state_of(row, store) == dst
    assert len(events) == len(before[1]) + 1
    etype, payload = events[-1]
    assert etype == "state_changed"
    assert json.loads(payload)["from"] == src and json.loads(payload)["to"] == dst
    assert apply_ok > 0
