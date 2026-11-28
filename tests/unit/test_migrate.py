# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Migrate step and startup schema checks (task 4.4; Requirements 4.2, 4.3, 4.8, 9.5)."""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import UTC, datetime

import pytest

from pixie_runtime import migrate
from pixie_runtime.clock import Clock
from pixie_runtime.migrations import MIGRATIONS, Migration
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.store import Store

V2 = Migration(2, "add_notes", "CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT);")
V3_BAD = Migration(3, "broken", "CREATE TABLE ok3 (id INTEGER);\nINSERT INTO no_such_table VALUES (1);")


class FakeClock(Clock):
    def __init__(self) -> None:
        self.ticks = 0

    def now(self) -> datetime:
        self.ticks += 1
        return datetime(2026, 1, 1, 0, 0, self.ticks, tzinfo=UTC)

    def monotonic(self) -> float:
        return 1000.0


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def paths(tmp_path, monkeypatch) -> RuntimePaths:
    monkeypatch.setenv("PIXIE_HOME", str(tmp_path / "home"))
    return RuntimePaths.resolve()


def _digest(paths) -> str:
    return hashlib.sha256(paths.store_file.read_bytes()).hexdigest()


def _version_rows(paths) -> list[int]:
    conn = sqlite3.connect(paths.store_file)
    try:
        return [r[0] for r in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]
    finally:
        conn.close()


def _tables(paths) -> set[str]:
    conn = sqlite3.connect(paths.store_file)
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


def test_missing_store_is_initialized_at_current_version(paths, clock):
    assert migrate.read_schema_version(paths) is None
    version = migrate.check_startup(paths, clock)
    assert version == MIGRATIONS[-1].version
    assert paths.store_file.exists()
    assert migrate.read_schema_version(paths) == version
    assert not paths.backups_dir.exists()


def test_store_open_initializes_missing_store(paths, clock):
    store = Store.open(paths, clock)
    store.close()
    assert migrate.read_schema_version(paths) == MIGRATIONS[-1].version


def test_current_store_passes_check_unchanged(paths, clock):
    migrate.initialize_store(paths, clock)
    before = _digest(paths)
    assert migrate.check_startup(paths, clock) == MIGRATIONS[-1].version
    assert _digest(paths) == before


def test_pending_migration_refuses_with_78_and_names_migrate(paths, clock):
    migrate.initialize_store(paths, clock)
    before = _digest(paths)
    with pytest.raises(migrate.PendingMigrationError) as err:
        migrate.check_startup(paths, clock, (*MIGRATIONS, V2))
    assert err.value.exit_code == 78
    assert "pixie migrate" in str(err.value)
    assert _digest(paths) == before
    assert not paths.backups_dir.exists()


def test_store_open_refuses_pending_without_starting(paths, clock, monkeypatch):
    migrate.initialize_store(paths, clock)
    before = _digest(paths)
    monkeypatch.setattr("pixie_runtime.store.check_startup", lambda p, c: migrate.check_startup(p, c, (*MIGRATIONS, V2)))
    with pytest.raises(migrate.SchemaError) as err:
        Store.open(paths, clock)
    assert err.value.exit_code == 78
    assert _digest(paths) == before


def test_newer_schema_refuses_with_78_reporting_both_versions(paths, clock):
    migrate.initialize_store(paths, clock, (*MIGRATIONS, V2))
    before = _digest(paths)
    with pytest.raises(migrate.NewerSchemaError) as err:
        migrate.check_startup(paths, clock)
    assert err.value.exit_code == 78
    assert err.value.store_version == 2 and err.value.supported_version == 1
    assert "2" in str(err.value) and "1" in str(err.value)
    assert _digest(paths) == before


def test_pending_listing(paths, clock):
    assert migrate.pending_migrations(paths, (*MIGRATIONS, V2)) == []  # missing Store
    migrate.initialize_store(paths, clock)
    assert migrate.pending_migrations(paths) == []
    assert [m.version for m in migrate.pending_migrations(paths, (*MIGRATIONS, V2, V3_BAD))] == [2, 3]


def test_migrate_backs_up_verifies_and_applies_in_order(paths, clock):
    migrate.initialize_store(paths, clock)
    result = migrate.migrate_store(paths, clock, (*MIGRATIONS, V2))
    assert (result.from_version, result.to_version, result.applied) == (1, 2, (2,))
    assert result.backup is not None and result.backup.is_relative_to(paths.backups_dir)
    assert _version_rows(paths) == [1, 2]
    assert "notes" in _tables(paths)
    # The backup holds the pre-migration Store and passes the same checks.
    conn = sqlite3.connect(result.backup)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == 1
        assert conn.execute(
            "SELECT value FROM runtime_state WHERE key='schema_version'"
        ).fetchone()[0] == "1"
    finally:
        conn.close()
    assert migrate.check_startup(paths, clock, (*MIGRATIONS, V2)) == 2


def test_migrate_with_nothing_pending_takes_no_backup(paths, clock):
    migrate.initialize_store(paths, clock)
    result = migrate.migrate_store(paths, clock)
    assert result.applied == () and result.backup is None
    assert not paths.backups_dir.exists()


def test_failed_migration_rolls_back_and_names_version_and_backup(paths, clock):
    migrate.initialize_store(paths, clock)
    with pytest.raises(migrate.MigrationFailed) as err:
        migrate.migrate_store(paths, clock, (*MIGRATIONS, V2, V3_BAD))
    exc = err.value
    assert exc.version == 3
    assert exc.backup is not None and exc.backup.exists()
    assert "3" in str(exc) and str(exc.backup) in str(exc)
    # V2 stays applied (own transaction); V3 left nothing behind, version stays at 2.
    assert _version_rows(paths) == [1, 2]
    assert "ok3" not in _tables(paths)
    conn = sqlite3.connect(paths.store_file)
    try:
        assert conn.execute("SELECT value FROM runtime_state WHERE key='schema_version'").fetchone()[0] == "2"
    finally:
        conn.close()


def test_failed_first_pending_migration_keeps_version(paths, clock):
    migrate.initialize_store(paths, clock)
    with pytest.raises(migrate.MigrationFailed) as err:
        migrate.migrate_store(paths, clock, (*MIGRATIONS, Migration(2, "bad", V3_BAD.sql)))
    assert err.value.version == 2
    assert _version_rows(paths) == [1]
    assert err.value.backup.exists()


def test_migrate_refuses_newer_schema_without_backup(paths, clock):
    migrate.initialize_store(paths, clock, (*MIGRATIONS, V2))
    before = _digest(paths)
    with pytest.raises(migrate.NewerSchemaError):
        migrate.migrate_store(paths, clock)
    assert _digest(paths) == before
    assert not paths.backups_dir.exists()


def test_checksum_mismatch_blocks_migrate(paths, clock):
    migrate.initialize_store(paths, clock)
    altered = Migration(1, MIGRATIONS[0].name, MIGRATIONS[0].sql + "\n-- edited")
    with pytest.raises(migrate.ChecksumMismatch):
        migrate.migrate_store(paths, clock, (altered, V2))
    assert not paths.backups_dir.exists()


def test_unverifiable_backup_is_removed_and_reported(paths, clock, monkeypatch):
    migrate.initialize_store(paths, clock)
    monkeypatch.setattr(migrate, "_recorded_version", lambda conn: 99 if "backups" in str(conn.execute("PRAGMA database_list").fetchone()[2]) else 1)
    with pytest.raises(migrate.BackupError):
        migrate.migrate_store(paths, clock, (*MIGRATIONS, V2))
    assert _version_rows(paths) == [1]
    assert not list(paths.backups_dir.rglob("*.db"))
