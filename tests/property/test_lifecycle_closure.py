# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Property 1: Lifecycle closure (task 4.6)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from pixie_runtime.clock import Clock
from pixie_runtime.lifecycle import STATES, TERMINAL_STATES, TRANSITIONS, InvalidState, TerminalState
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.repo import transition_task
from pixie_runtime.store import Store

# Requirement 5.13, written out independently of the module under test.
ALLOWED = {
    "queued": {"running", "cancelled"},
    "running": {"awaiting_approval", "succeeded", "failed", "blocked", "queued", "cancelled"},
    "awaiting_approval": {"running", "queued", "failed", "succeeded", "blocked", "cancelled"},
    "blocked": {"queued", "failed", "cancelled"},
    "succeeded": set(),
    "failed": set(),
    "cancelled": set(),
}
TERMINAL = {"succeeded", "failed", "cancelled"}


class FakeClock(Clock):
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return 1000.0


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("PIXIE_HOME", str(tmp_path / "home"))
    s = Store.open(RuntimePaths.resolve(), FakeClock())
    yield s
    s.close()


def _new_task(store) -> int:
    def fn(conn):
        return conn.execute(
            "INSERT INTO tasks(kind, request, project_dir, profile, results_dir, state, timeout_s,"
            " created_at, updated_at) VALUES ('cli','r','/p','read-only','/r','queued',300,1,1)"
        ).lastrowid

    return store.run(fn)


def _snapshot(store, task_id):
    def fn(conn):
        t = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        n = conn.execute("SELECT COUNT(*) FROM events WHERE task_id=?", (task_id,)).fetchone()[0]
        return tuple(t), n

    return store.run(fn)


def test_table_is_the_5_13_table():
    assert {s: set(t) for s, t in TRANSITIONS.items()} == ALLOWED
    assert STATES == set(ALLOWED)
    assert TERMINAL_STATES == TERMINAL


# Feature: pixie-phase0-runtime, Property 1: Lifecycle closure
# **Validates: Requirements 4.6, 5.1, 5.2, 5.13**
@settings(
    max_examples=150,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(requests=st.lists(st.sampled_from(sorted(STATES) + ["paused", ""]), max_size=25))
def test_lifecycle_closure(store, requests):
    clock = FakeClock()
    tid = _new_task(store)
    model = "queued"
    for requested in requests:
        before = _snapshot(store, tid)
        if requested in ALLOWED[model]:
            transition_task(store, clock, tid, requested)
            model = requested
            after = _snapshot(store, tid)
            assert after[1] == before[1] + 1
        else:
            # An unknown target is never a State, so it is INVALID_STATE even from a terminal Task.
            known_terminal = model in TERMINAL and requested in STATES
            expected = TerminalState if known_terminal else InvalidState
            with pytest.raises(expected) as info:
                transition_task(store, clock, tid, requested)
            assert info.value.current == model
            assert info.value.requested == requested
            assert model in str(info.value.details()) and requested in str(info.value.details())
            # unchanged task row and no Event recorded
            assert _snapshot(store, tid) == before
        # always exactly one of the seven States, matching the model
        state = _snapshot(store, tid)[0][list(_columns(store)).index("state")]
        assert state in STATES
        assert state == model
        if model in TERMINAL:
            frozen = _snapshot(store, tid)
            for target in sorted(STATES):
                with pytest.raises(TerminalState):
                    transition_task(store, clock, tid, target)
            assert _snapshot(store, tid) == frozen


def _columns(store):
    return [r["name"] for r in store.run(lambda c: c.execute("PRAGMA table_info(tasks)").fetchall())]
