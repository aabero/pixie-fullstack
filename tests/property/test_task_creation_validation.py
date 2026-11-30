# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Property 27: Task creation validation (task 6.10)."""
from __future__ import annotations

import tempfile
from datetime import UTC, datetime
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from pixie_runtime.clock import Clock
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.store import Store
from pixie_runtime.tasks import InvalidArgument, TaskDefaults, TaskService


class FixedClock(Clock):
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return 0.0


_kinds = st.sampled_from(["cli", "scheduled", "manual"])
_requests = st.text(min_size=1, max_size=40).filter(lambda s: s.strip())
_absent = st.sampled_from([None, ""])
_profiles = st.sampled_from(["read-only", "workspace-write"])


# Feature: pixie-phase0-runtime, Property 27: Task creation validation
# **Validates: Requirements 8.1**
@settings(max_examples=100, deadline=None)
@given(
    kind=_kinds,
    request=_requests,
    missing_dir=st.booleans(),
    missing_profile=st.booleans(),
    dir_absent=_absent,
    profile_absent=_absent,
    profile=_profiles,
)
def test_creation_without_project_dir_or_profile_is_rejected(
    kind, request, missing_dir, missing_profile, dir_absent, profile_absent, profile
) -> None:
    if not (missing_dir or missing_profile):
        missing_dir = True
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        proj = root / "proj"
        proj.mkdir()
        paths = RuntimePaths(root / "home")
        clock = FixedClock()
        store = Store.open(paths, clock)
        try:
            service = TaskService(store, clock, paths, TaskDefaults())
            try:
                service.create(
                    request=request,
                    kind=kind,
                    project_dir=dir_absent if missing_dir else str(proj),
                    profile=profile_absent if missing_profile else profile,
                )
            except InvalidArgument as exc:
                expected = {"project_dir"} if missing_dir else {"profile"}
                if missing_dir and missing_profile:
                    expected = {"project_dir", "profile"}
                assert exc.field in expected
                assert exc.field in str(exc)
            else:
                raise AssertionError("creation without project_dir/profile was accepted")
            count = store.run(lambda c: c.execute("SELECT COUNT(*) FROM tasks").fetchone()[0])
            assert count == 0
        finally:
            store.close()
