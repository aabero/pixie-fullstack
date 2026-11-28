# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""The Store: one SQLite file under the Runtime_Home, owned by one dedicated DB thread.

Every statement runs on that thread. A caller submits a function that receives the
connection inside an open transaction. Before `COMMIT` the thread checks the caller's
deadline against the injected Clock and issues `ROLLBACK` if it has passed (12.3), so a
late commit cannot exist after the client was told the operation failed.
"""

from __future__ import annotations

import asyncio
import queue
import sqlite3
import threading
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any, TypeVar

from pixie_runtime.clock import Clock, SystemClock
from pixie_runtime.migrate import check_startup
from pixie_runtime.paths import RuntimePaths

T = TypeVar("T")

DEFAULT_COMMIT_DEADLINE_S = 10.0
BUSY_TIMEOUT_MS = 5000


class StoreError(Exception):
    """Any Store failure that is not a deadline miss (maps to STORE_ERROR)."""


class CommitDeadlineExceeded(StoreError):
    """The deadline passed before COMMIT; the transaction was rolled back."""


class StoreClosed(StoreError):
    """The DB thread is not accepting work."""


def _connect(path: str) -> sqlite3.Connection:
    # check_same_thread stays True: only the DB thread may touch the connection.
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


class Store:
    """Handle to the Store. Create with `Store.open`; always `close()` it."""

    def __init__(self, paths: RuntimePaths, clock: Clock | None = None) -> None:
        self._paths = paths
        self._clock = clock or SystemClock()
        self._jobs: queue.Queue[tuple[Callable[[sqlite3.Connection], Any], float | None, Future[Any]] | None] = (
            queue.Queue()
        )
        self._lock = threading.Lock()
        self._closed = False
        self._thread = threading.Thread(target=self._run, name="pixie-db", daemon=True)
        self._ready: Future[None] = Future()

    @classmethod
    def open(cls, paths: RuntimePaths, clock: Clock | None = None) -> Store:
        """Run the startup schema check, then start the DB thread.

        A missing Store is initialized; a pending migration or newer schema raises a
        `SchemaError` with `exit_code == 78` before the Store file is touched.
        """
        paths.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        check_startup(paths, clock or SystemClock())
        store = cls(paths, clock)
        store._thread.start()
        store._ready.result()
        return store

    @property
    def path(self):
        return self._paths.store_file

    @property
    def thread_ident(self) -> int | None:
        return self._thread.ident

    def deadline_from_now(self, seconds: float = DEFAULT_COMMIT_DEADLINE_S) -> float:
        """A deadline on the Clock's monotonic scale."""
        return self._clock.monotonic() + seconds

    # -- DB thread ---------------------------------------------------------------

    def _run(self) -> None:
        try:
            conn = _connect(str(self._paths.store_file))
        except BaseException as exc:  # noqa: BLE001 - reported to opener
            self._ready.set_exception(StoreError(f"cannot open Store: {exc}"))
            return
        self._ready.set_result(None)
        try:
            while True:
                job = self._jobs.get()
                if job is None:
                    break
                fn, deadline, fut = job
                if not fut.set_running_or_notify_cancel():
                    continue
                try:
                    fut.set_result(self._transact(conn, fn, deadline))
                except BaseException as exc:  # noqa: BLE001 - delivered to caller
                    fut.set_exception(exc)
        finally:
            conn.close()

    def _transact(self, conn: sqlite3.Connection, fn: Callable[[sqlite3.Connection], T], deadline: float | None) -> T:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.Error as exc:
            raise StoreError(str(exc)) from exc
        try:
            result = fn(conn)
            if deadline is not None and self._clock.monotonic() > deadline:
                raise CommitDeadlineExceeded("commit deadline passed; rolled back")
            conn.execute("COMMIT")
            return result
        except BaseException as exc:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            if isinstance(exc, sqlite3.Error):
                raise StoreError(str(exc)) from exc
            raise

    # -- public API --------------------------------------------------------------

    def submit(self, fn: Callable[[sqlite3.Connection], T], deadline: float | None = None) -> Future[T]:
        """Queue `fn(conn)` for the DB thread, inside one transaction.

        `deadline` is a Clock.monotonic() value; None means no deadline.
        """
        fut: Future[T] = Future()
        with self._lock:
            if self._closed:
                raise StoreClosed("Store is closed")
            self._jobs.put((fn, deadline, fut))
        return fut

    def run(self, fn: Callable[[sqlite3.Connection], T], deadline: float | None = None) -> T:
        """Blocking form of `submit`. Do not call from the event loop."""
        return self.submit(fn, deadline).result()

    async def run_async(self, fn: Callable[[sqlite3.Connection], T], deadline: float | None = None) -> T:
        return await asyncio.wrap_future(self.submit(fn, deadline))

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._jobs.put(None)
        self._thread.join()

