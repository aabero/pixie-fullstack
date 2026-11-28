# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Property 4: Migration safety (task 4.9). Synthetic migrations, temporary directories only."""

from __future__ import annotations

import hashlib
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from pixie_runtime import migrate
from pixie_runtime.clock import Clock
from pixie_runtime.migrations import MIGRATIONS, Migration
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.store import Store


class FakeClock(Clock):
    def __init__(self) -> None:
        self.ticks = 0

    def now(self) -> datetime:
        self.ticks += 1
        return datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC).replace(microsecond=self.ticks)

    def monotonic(self) -> float:
        return 1000.0


def _good(version: int) -> Migration:
    return Migration(version, f"synthetic_{version}", f"CREATE TABLE syn_{version} (id INTEGER PRIMARY KEY, v TEXT);")


def _bad(version: int) -> Migration:
    # A statement succeeds first, then the migration fails: the whole migration must roll back.
    sql = f"CREATE TABLE syn_{version} (id INTEGER);\nINSERT INTO no_such_table_{version} VALUES (1);"
    return Migration(version, f"synthetic_{version}", sql)


def _paths(root: str) -> RuntimePaths:
    return RuntimePaths.resolve({"PIXIE_HOME": str(Path(root) / "home")})


def _digest(paths: RuntimePaths) -> str:
    return hashlib.sha256(paths.store_file.read_bytes()).hexdigest()


def _rows(paths_file: Path):
    conn = sqlite3.connect(f"{paths_file.resolve().as_uri()}?mode=ro", uri=True)
    try:
        versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY rowid")]
        applied_at = [r[0] for r in conn.execute("SELECT applied_at FROM schema_migrations ORDER BY rowid")]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        state = conn.execute("SELECT value FROM runtime_state WHERE key='schema_version'").fetchone()[0]
        return versions, applied_at, tables, state
    finally:
        conn.close()


@st.composite
def failure_plans(draw):
    """Extra version numbers (above 1), how many are already applied, and the failing index."""
    extras = draw(st.lists(st.integers(2, 60), min_size=1, max_size=6, unique=True).map(sorted))
    applied = draw(st.integers(0, len(extras) - 1))
    fail_at = draw(st.integers(applied, len(extras) - 1))
    return extras, applied, fail_at


# Feature: pixie-phase0-runtime, Property 4: Migration safety
@settings(max_examples=120, deadline=None)
@given(plan=failure_plans())
def test_failed_migration_keeps_previous_version_and_backup(plan):
    extras, applied, fail_at = plan
    with tempfile.TemporaryDirectory() as root:
        paths = _paths(root)
        clock = FakeClock()
        base = (*MIGRATIONS, *(_good(v) for v in extras[:applied]))
        migrate.initialize_store(paths, clock, base)
        start_versions = _rows(paths.store_file)[0]
        start_version = start_versions[-1]

        full = (*base, *(_good(v) if i != fail_at else _bad(v) for i, v in enumerate(extras) if i >= applied))
        k = extras[fail_at]
        expected_ok = [v for v in extras[applied:fail_at]]

        with pytest.raises(migrate.MigrationFailed) as err:
            migrate.migrate_store(paths, clock, full)

        # Reports k and the backup location.
        assert err.value.version == k
        assert err.value.backup is not None
        assert str(k) in str(err.value) and str(err.value.backup) in str(err.value)

        # Version stays at k-1 (the last success), earlier migrations applied in ascending order.
        versions, applied_at, tables, state = _rows(paths.store_file)
        assert versions == [*start_versions, *expected_ok]
        assert versions == sorted(versions)
        assert applied_at == sorted(applied_at)
        assert migrate.read_schema_version(paths) == versions[-1]
        assert int(state) == versions[-1]
        assert versions[-1] < k
        # The failing migration left nothing behind, even its statement that succeeded.
        assert f"syn_{k}" not in tables
        for v in expected_ok:
            assert f"syn_{v}" in tables

        # The backup is still in place and holds the pre-migration version.
        backup = err.value.backup
        assert backup.is_file() and backup.is_relative_to(paths.backups_dir)
        assert _rows(backup)[0] == start_versions
        assert start_version == (1 if applied == 0 else extras[applied - 1])


@st.composite
def refusal_plans(draw):
    extras = draw(st.lists(st.integers(2, 60), min_size=1, max_size=5, unique=True).map(sorted))
    store_count = draw(st.integers(0, len(extras)))
    supported_count = draw(st.integers(0, len(extras)).filter(lambda n: n != store_count))
    return extras, store_count, supported_count


# Feature: pixie-phase0-runtime, Property 4: Migration safety
@settings(max_examples=120, deadline=None)
@given(plan=refusal_plans())
def test_newer_or_pending_store_is_refused_without_modification(plan):
    extras, store_count, supported_count = plan
    with tempfile.TemporaryDirectory() as root:
        paths = _paths(root)
        clock = FakeClock()
        store_set = (*MIGRATIONS, *(_good(v) for v in extras[:store_count]))
        supported_set = (*MIGRATIONS, *(_good(v) for v in extras[:supported_count]))
        migrate.initialize_store(paths, clock, store_set)
        before = _digest(paths)

        expected = migrate.PendingMigrationError if store_count < supported_count else migrate.NewerSchemaError
        with pytest.raises(expected) as err:
            migrate.check_startup(paths, clock, supported_set)
        assert err.value.exit_code == 78
        assert _digest(paths) == before
        assert not paths.backups_dir.exists()


# Feature: pixie-phase0-runtime, Property 4: Migration safety
@settings(max_examples=100, deadline=None)
@given(extras=st.lists(st.integers(2, 60), min_size=1, max_size=5, unique=True).map(sorted))
def test_store_open_refuses_newer_store_without_modification(extras):
    with tempfile.TemporaryDirectory() as root:
        paths = _paths(root)
        clock = FakeClock()
        migrate.initialize_store(paths, clock, (*MIGRATIONS, *(_good(v) for v in extras)))
        before = _digest(paths)
        with pytest.raises(migrate.NewerSchemaError) as err:
            Store.open(paths, clock)
        assert err.value.exit_code == 78
        assert _digest(paths) == before
