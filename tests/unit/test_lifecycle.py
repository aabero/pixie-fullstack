# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Lifecycle table and atomic transitions (task 4.5; requirements 4.4, 4.6, 5.1, 5.2, 5.13)."""

from __future__ import annotations

import itertools
import json
from datetime import UTC, datetime

import pytest

from pixie_runtime.clock import Clock
from pixie_runtime.lifecycle import (
    STATES,
    TERMINAL_STATES,
    TRANSITIONS,
    InvalidState,
    TerminalState,
    check_transition,
)
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.repo import TaskNotFound, transition_task
from pixie_runtime.store import CommitDeadlineExceeded, Store, StoreError

# Requirement 5.13, written out independently of the module under test.
ALLOWED = {
    ("queued", "running"), ("queued", "cancelled"),
    ("running", "awaiting_approval"), ("running", "succeeded"), ("running", "failed"),
    ("running", "blocked"), ("running", "queued"), ("running", "cancelled"),
    ("awaiting_approval", "running"), ("awaiting_approval", "queued"),
    ("awaiting_approval", "failed"), ("awaiting_approval", "succeeded"),
    ("awaiting_approval", "blocked"), ("awaiting_approval", "cancelled"),
    ("blocked", "queued"), ("blocked", "failed"), ("blocked", "cancelled"),
}  # fmt: skip
ALL_PAIRS = list(itertools.product(sorted(STATES), sorted(STATES)))
REJECTED = [p for p in ALL_PAIRS if p not in ALLOWED]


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


def _new_task(store, state):
    def fn(conn):
        return conn.execute(
            "INSERT INTO tasks(kind, request, project_dir, profile, results_dir, state, timeout_s,"
            " created_at, updated_at) VALUES ('cli','r','/p','read-only','/r',?,300,1,1)",
            (state,),
        ).lastrowid

    return store.run(fn)


def _snapshot(store, task_id):
    def fn(conn):
        t = conn.execute("SELECT state, updated_at, finished_at FROM tasks WHERE id=?", (task_id,)).fetchone()
        n = conn.execute("SELECT COUNT(*) FROM events WHERE task_id=?", (task_id,)).fetchone()[0]
        return tuple(t), n

    return store.run(fn)


def test_table_matches_5_13():
    assert {(a, b) for a, targets in TRANSITIONS.items() for b in targets} == ALLOWED
    assert set(TRANSITIONS) == STATES
    assert TERMINAL_STATES == {"succeeded", "failed", "cancelled"}
    assert all(not TRANSITIONS[s] for s in TERMINAL_STATES)


@pytest.mark.parametrize(("current", "requested"), sorted(ALLOWED))
def test_allowed_transition_commits_state_and_event(store, clock, current, requested):
    tid = _new_task(store, current)
    event_id = transition_task(store, clock, tid, requested)

    def read(conn):
        t = conn.execute("SELECT state, updated_at, finished_at FROM tasks WHERE id=?", (tid,)).fetchone()
        e = conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        return t, e

    t, e = store.run(read)
    now_ms = int(clock.now().timestamp() * 1000)
    assert t["state"] == requested
    assert t["updated_at"] == now_ms
    assert t["finished_at"] == (now_ms if requested in TERMINAL_STATES else None)
    assert (e["type"], e["task_id"], e["ts"]) == ("state_changed", tid, now_ms)
    assert json.loads(e["payload_json"]) == {"from": current, "to": requested}


@pytest.mark.parametrize(("current", "requested"), REJECTED)
def test_rejected_transition_leaves_state_and_writes_no_event(store, clock, current, requested):
    tid = _new_task(store, current)
    before = _snapshot(store, tid)
    expected = TerminalState if current in TERMINAL_STATES else InvalidState
    with pytest.raises(expected) as info:
        transition_task(store, clock, tid, requested)
    assert info.value.code == ("TERMINAL" if current in TERMINAL_STATES else "INVALID_STATE")
    assert info.value.details() == {"current": current, "requested": requested}
    assert _snapshot(store, tid) == before


def test_unknown_target_state_is_invalid_state(store, clock):
    tid = _new_task(store, "queued")
    before = _snapshot(store, tid)
    with pytest.raises(InvalidState):
        transition_task(store, clock, tid, "paused")
    assert _snapshot(store, tid) == before


def test_check_transition_pure():
    check_transition("queued", "running")
    with pytest.raises(TerminalState):
        check_transition("failed", "failed")
    with pytest.raises(InvalidState):
        check_transition("queued", "queued")


def test_missing_task_is_not_found(store, clock):
    with pytest.raises(TaskNotFound):
        transition_task(store, clock, 999, "running")


def test_error_fields_payload_and_attempt_recorded(store, clock):
    tid = _new_task(store, "running")
    transition_task(
        store, clock, tid, "blocked",
        error_category="authentication", error_message="re-authenticate", payload={"why": "auth"},
    )  # fmt: skip

    def read(conn):
        t = conn.execute("SELECT error_category, error_message FROM tasks WHERE id=?", (tid,)).fetchone()
        e = conn.execute("SELECT payload_json FROM events WHERE task_id=?", (tid,)).fetchone()
        return tuple(t), json.loads(e[0])

    assert store.run(read) == (
        ("authentication", "re-authenticate"),
        {"why": "auth", "from": "running", "to": "blocked"},
    )


def test_event_failure_rolls_back_state_change(store, clock):
    tid = _new_task(store, "running")
    store.run(
        lambda c: c.execute(
            "CREATE TRIGGER fail_event BEFORE INSERT ON events BEGIN SELECT RAISE(ABORT, 'boom'); END"
        )
    )
    before = _snapshot(store, tid)
    with pytest.raises(StoreError):
        transition_task(store, clock, tid, "succeeded")
    store.run(lambda c: c.execute("DROP TRIGGER fail_event"))
    assert _snapshot(store, tid) == before


def test_commit_deadline_rolls_back_state_and_event(store, clock):
    tid = _new_task(store, "queued")
    before = _snapshot(store, tid)
    with pytest.raises(CommitDeadlineExceeded):
        transition_task(store, clock, tid, "running", deadline=clock.monotonic() - 1)
    assert _snapshot(store, tid) == before
    # The Task is still usable afterwards.
    transition_task(store, clock, tid, "running")
    assert _snapshot(store, tid)[0][0] == "running"
