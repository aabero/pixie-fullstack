# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Store schema migrations and the startup schema check (Requirements 4.2, 4.3, 4.8, 9.5; D26).

The migrate step is an offline, Operator-invoked tool: it opens the Store file directly
while the Runtime is stopped. The startup check never applies a migration. It initializes
a missing Store, and otherwise refuses (exit 78) on a pending migration or a newer schema,
reading the Store through a read-only connection so the file is left untouched.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pixie_runtime.clock import Clock
from pixie_runtime.migrations import MIGRATIONS, Migration
from pixie_runtime.paths import RuntimePaths

EXIT_REFUSED = 78  # sysexits EX_CONFIG: the unit stops restarting after repeated failures
EXIT_ERROR = 1
MIGRATE_COMMAND = "pixie migrate"
BACKUP_FILE_NAME = "pixie.db"


class SchemaError(Exception):
    """Base class. `exit_code` is what the calling process should exit with."""

    exit_code = EXIT_ERROR


class PendingMigrationError(SchemaError):
    exit_code = EXIT_REFUSED

    def __init__(self, store_version: int, supported: int, pending: Sequence[int]) -> None:
        self.store_version = store_version
        self.supported_version = supported
        self.pending_versions = tuple(pending)
        super().__init__(
            f"Store schema version {store_version} has pending migration(s) "
            f"{', '.join(str(v) for v in pending)} (supported {supported}); run: {MIGRATE_COMMAND}"
        )


class NewerSchemaError(SchemaError):
    exit_code = EXIT_REFUSED

    def __init__(self, store_version: int, supported: int) -> None:
        self.store_version = store_version
        self.supported_version = supported
        super().__init__(
            f"Store schema version {store_version} is newer than the highest supported version "
            f"{supported}; the Store was not modified"
        )


class BackupError(SchemaError):
    pass


class ChecksumMismatch(SchemaError):
    def __init__(self, version: int) -> None:
        self.version = version
        super().__init__(f"applied migration {version} does not match the shipped migration (checksum)")


class MigrationFailed(SchemaError):
    def __init__(self, version: int, backup: Path | None, cause: BaseException) -> None:
        self.version = version
        self.backup = backup
        self.cause = cause
        super().__init__(
            f"migration {version} failed and was rolled back: {cause}; "
            f"the Store stays at the previous version; backup: {backup}"
        )


@dataclass(frozen=True)
class MigrateResult:
    from_version: int
    to_version: int
    applied: tuple[int, ...]
    backup: Path | None


# -- helpers ---------------------------------------------------------------------


def split_statements(script: str) -> list[str]:
    """Split a script into statements; trigger bodies stay whole (they contain `;`)."""
    statements: list[str] = []
    buf: list[str] = []
    for line in script.splitlines():
        buf.append(line)
        candidate = "\n".join(buf).strip()
        if candidate and sqlite3.complete_statement(candidate):
            statements.append(candidate)
            buf = []
    if "\n".join(buf).strip():
        raise SchemaError("incomplete statement in migration script")
    return statements


def _latest(migrations: Sequence[Migration]) -> int:
    return migrations[-1].version if migrations else 0


def _connect_ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def _connect_rw(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), isolation_level=None)
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _has_tables(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0] > 0


def _recorded_version(conn: sqlite3.Connection) -> int:
    has = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'").fetchone()
    if not has:
        return 0
    return conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]


def store_is_missing(paths: RuntimePaths) -> bool:
    """True when there is no Store file, or the file holds no tables (an aborted creation)."""
    if not paths.store_file.exists():
        return True
    conn = _connect_ro(paths.store_file)
    try:
        return not _has_tables(conn)
    finally:
        conn.close()


def read_schema_version(paths: RuntimePaths) -> int | None:
    """Recorded schema version via a read-only connection; None if there is no Store."""
    if store_is_missing(paths):
        return None
    conn = _connect_ro(paths.store_file)
    try:
        return _recorded_version(conn)
    finally:
        conn.close()


def pending_migrations(
    paths: RuntimePaths, migrations: Sequence[Migration] = MIGRATIONS
) -> list[Migration]:
    """Migrations above the recorded version, ascending. Empty for a missing Store."""
    version = read_schema_version(paths)
    if version is None:
        return []
    return [m for m in sorted(migrations, key=lambda m: m.version) if m.version > version]


def _apply(conn: sqlite3.Connection, migration: Migration, clock: Clock) -> None:
    """Apply one migration inside its own transaction, or roll it back and re-raise."""
    now_ms = int(clock.now().timestamp() * 1000)
    conn.execute("BEGIN IMMEDIATE")
    try:
        for statement in split_statements(migration.sql):
            conn.execute(statement)
        conn.execute(
            "INSERT INTO schema_migrations(version, name, applied_at, checksum) VALUES (?,?,?,?)",
            (migration.version, migration.name, now_ms, migration.checksum),
        )
        conn.execute(
            "INSERT OR REPLACE INTO runtime_state(key, value) VALUES ('schema_version', ?)",
            (str(migration.version),),
        )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


# -- backup ----------------------------------------------------------------------


def backup_store(paths: RuntimePaths, clock: Clock) -> Path:
    """Copy the Store with the SQLite backup API into backups/<timestamp>/ and verify it.

    Verification: `PRAGMA integrity_check` returns `ok` and the copy records the same
    schema version as the source. A copy that fails verification is removed.
    """
    stamp = clock.now().strftime("%Y%m%dT%H%M%S%fZ")
    target_dir = paths.backups_dir / stamp
    suffix = 0
    while target_dir.exists():
        suffix += 1
        target_dir = paths.backups_dir / f"{stamp}-{suffix}"
    target_dir.mkdir(parents=True, mode=0o700)
    target = target_dir / BACKUP_FILE_NAME
    try:
        src = _connect_ro(paths.store_file)
        try:
            dst = sqlite3.connect(str(target))
            try:
                src.backup(dst)
            finally:
                dst.close()
            expected = _recorded_version(src)
        finally:
            src.close()
        check = _connect_ro(target)
        try:
            result = check.execute("PRAGMA integrity_check").fetchone()[0]
            copied = _recorded_version(check)
        finally:
            check.close()
        if result != "ok":
            raise BackupError(f"backup integrity check failed: {result}")
        if copied != expected:
            raise BackupError(f"backup records schema version {copied}, expected {expected}")
    except BaseException as exc:
        target.unlink(missing_ok=True)
        try:
            target_dir.rmdir()
        except OSError:
            pass
        if isinstance(exc, BackupError):
            raise
        raise BackupError(f"cannot back up the Store: {exc}") from exc
    return target


# -- public flows ----------------------------------------------------------------


def initialize_store(
    paths: RuntimePaths, clock: Clock, migrations: Sequence[Migration] = MIGRATIONS
) -> int:
    """Create a missing Store at the current schema version (no backup: nothing to lose)."""
    paths.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = _connect_rw(paths.store_file)
    try:
        for migration in sorted(migrations, key=lambda m: m.version):
            try:
                _apply(conn, migration, clock)
            except sqlite3.Error as exc:
                raise MigrationFailed(migration.version, None, exc) from exc
    finally:
        conn.close()
    return _latest(migrations)


def check_startup(
    paths: RuntimePaths, clock: Clock, migrations: Sequence[Migration] = MIGRATIONS
) -> int:
    """Startup schema check. Returns the Store schema version once the Store is usable.

    Missing Store: initialized automatically. Pending migration or newer schema: raises
    an error with `exit_code == 78` and leaves the Store file untouched.
    """
    supported = _latest(migrations)
    version = read_schema_version(paths)
    if version is None:
        return initialize_store(paths, clock, migrations)
    if version > supported:
        raise NewerSchemaError(version, supported)
    if version < supported:
        raise PendingMigrationError(
            version, supported, [m.version for m in migrations if m.version > version]
        )
    return version


def migrate_store(
    paths: RuntimePaths, clock: Clock, migrations: Sequence[Migration] = MIGRATIONS
) -> MigrateResult:
    """Apply pending migrations in ascending order, one transaction each, after a backup.

    On failure the failing migration is rolled back, the recorded version stays at the
    last success, the backup stays in place and `MigrationFailed` names both.
    """
    ordered = sorted(migrations, key=lambda m: m.version)
    supported = _latest(ordered)
    version = read_schema_version(paths)
    if version is None:
        initialize_store(paths, clock, ordered)
        return MigrateResult(0, supported, tuple(m.version for m in ordered), None)
    if version > supported:
        raise NewerSchemaError(version, supported)

    conn = _connect_ro(paths.store_file)
    try:
        applied_rows = {r[0]: r[1] for r in conn.execute("SELECT version, checksum FROM schema_migrations")}
    finally:
        conn.close()
    for m in ordered:
        if m.version in applied_rows and applied_rows[m.version] != m.checksum:
            raise ChecksumMismatch(m.version)

    pending = [m for m in ordered if m.version > version]
    if not pending:
        return MigrateResult(version, version, (), None)

    backup = backup_store(paths, clock)
    done: list[int] = []
    conn = _connect_rw(paths.store_file)
    try:
        for migration in pending:
            try:
                _apply(conn, migration, clock)
            except BaseException as exc:
                raise MigrationFailed(migration.version, backup, exc) from exc
            done.append(migration.version)
    finally:
        conn.close()
    return MigrateResult(version, done[-1], tuple(done), backup)
