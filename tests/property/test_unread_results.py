# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Property 29: Unread results (task 6.13)."""
from __future__ import annotations

import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from pixie_runtime.clock import Clock
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.repo import epoch_ms
from pixie_runtime.results import ResultService, insert_result
from pixie_runtime.store import Store
from pixie_runtime.tasks import TaskDefaults, TaskService


class TickClock(Clock):
    def __init__(self) -> None:
        self.t = datetime(2026, 1, 1, tzinfo=UTC)

    def now(self) -> datetime:
        return self.t

    def monotonic(self) -> float:
        return 0.0

    def tick(self) -> None:
        self.t += timedelta(seconds=1)


# An operation is (kind, index). `index` picks an existing Result modulo the count.
OPS = st.lists(
    st.tuples(
        st.sampled_from(["add", "get", "get_task", "list", "list_unread", "mark"]),
        st.integers(min_value=0, max_value=50),
    ),
    max_size=30,
)


# Feature: pixie-phase0-runtime, Property 29: Unread results
# **Validates: Requirements 11.12**
@settings(max_examples=100, deadline=None)
@given(ops=OPS)
def test_unread_count_equals_results_not_explicitly_marked_read(ops) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        proj = root / "proj"
        proj.mkdir()
        clock = TickClock()
        store = Store.open(RuntimePaths(root / "home"), clock)
        try:
            tasks = TaskService(store, clock, RuntimePaths(root / "home"), TaskDefaults(allowed_roots=(proj,)))
            svc = ResultService(store, clock)
            ids: list[int] = []  # Result ids in creation order
            task_of: dict[int, int] = {}
            read: set[int] = set()  # model: explicitly marked read

            def check() -> None:
                assert svc.unread_count() == len(ids) - len(read)
                unread = {r["id"] for r in svc.list(unread_only=True)}
                assert unread == set(ids) - read
                for r in svc.list():
                    assert r["read"] == (r["id"] in read)

            for kind, n in ops:
                clock.tick()
                if kind == "add":
                    t = tasks.create(request="x", project_dir=str(proj), profile="read-only")
                    rid = store.run(lambda c, tid=t["id"]: insert_result(c, tid, "succeeded", epoch_ms(clock)))
                    ids.append(rid)
                    task_of[rid] = t["id"]
                elif not ids:
                    continue
                else:
                    rid = ids[n % len(ids)]
                    if kind == "get":
                        assert svc.get(rid)["read"] == (rid in read)
                    elif kind == "get_task":
                        assert svc.get(task_id=task_of[rid])["read"] == (rid in read)
                    elif kind == "list":
                        svc.list()
                    elif kind == "list_unread":
                        svc.list(unread_only=True)
                    else:
                        assert svc.mark_read(rid)["read"] is True
                        read.add(rid)
                check()
        finally:
            store.close()
