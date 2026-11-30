# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Result service and result file (task 6.3; Requirements 8.10, 11.12, 13.4, 14.6).

`list`, `get`, `mark_read` and `unread_count` back the `results.*` RPC methods. A Result
is marked read only by an explicit `mark_read` call, never by `get` or `list`.
"""
from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pixie_runtime.clock import Clock
from pixie_runtime.repo import epoch_ms
from pixie_runtime.store import Store
from pixie_runtime.tasks import MAX_LIST_LIMIT, InvalidArgument, NotFound

RESULT_FILE_NAME = "result.md"
MAX_RESULT_FILE_BYTES = 10 * 1024 * 1024
TRUNCATION_NOTE = "\n\n[truncated: result exceeded 10 MB]\n"


def write_result_file(results_dir: str | Path, text: str) -> Path:
    """Write the agent's final output to `<results_dir>/result.md` (read-only profile, 8.10).

    The Runtime, not the agent, writes this file. Output over 10 MB is cut at a UTF-8
    boundary and marked. The write is atomic (temp file, fsync, rename). Raises OSError
    on failure so the caller can record a persistence error (14.2).
    """
    directory = Path(results_dir)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = text.encode("utf-8")
    if len(data) > MAX_RESULT_FILE_BYTES:
        note = TRUNCATION_NOTE.encode()
        data = data[: MAX_RESULT_FILE_BYTES - len(note)].decode("utf-8", errors="ignore").encode() + note
    target = directory / RESULT_FILE_NAME
    tmp = directory / (RESULT_FILE_NAME + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return target


def insert_result(
    conn: sqlite3.Connection,
    task_id: int,
    status: str,
    now_ms: int,
    *,
    summary: str | None = None,
    result_path: str | None = None,
    artifacts: Sequence[str] | None = None,
    output_ref: str | None = None,
) -> int:
    """Insert the Result row inside the caller's transaction (used by the Worker, 6.5)."""
    cur = conn.execute(
        "INSERT INTO results(task_id, status, summary, result_path, artifacts_json, output_ref, created_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (task_id, status, summary, result_path,
         json.dumps(list(artifacts)) if artifacts is not None else None, output_ref, now_ms),
    )  # fmt: skip
    return int(cur.lastrowid)


def _result_dict(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    art = out.pop("artifacts_json")
    out["artifacts"] = json.loads(art) if art else []
    out["read"] = out["read_at"] is not None
    out["deliveries"] = [
        dict(d)
        for d in conn.execute(
            "SELECT id, channel, status, attempted_at, last_error FROM deliveries"
            " WHERE result_id = ? ORDER BY id",
            (out["id"],),
        )
    ]
    return out


class ResultService:
    def __init__(self, store: Store, clock: Clock) -> None:
        self._store = store
        self._clock = clock

    def list(self, *, unread_only: bool = False, limit: int = MAX_LIST_LIMIT) -> list[dict[str, Any]]:
        """Results newest first by creation time (14.6), each with its Delivery records."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIST_LIMIT:
            raise InvalidArgument("limit", f"limit must be an integer from 1 to {MAX_LIST_LIMIT}")
        sql = "SELECT * FROM results"
        if unread_only:
            sql += " WHERE read_at IS NULL"
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"

        def _tx(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            return [_result_dict(conn, r) for r in conn.execute(sql, (limit,))]

        return self._store.run(_tx)

    def get(self, result_id: int | None = None, *, task_id: int | None = None) -> dict[str, Any]:
        """One Result by Result id or Task id. Reading does not mark it read (11.12)."""
        if (result_id is None) == (task_id is None):
            raise InvalidArgument("result_id", "give exactly one of result_id or task_id")

        def _tx(conn: sqlite3.Connection) -> dict[str, Any]:
            return self._fetch(conn, result_id, task_id)

        return self._store.run(_tx)

    @staticmethod
    def _fetch(conn: sqlite3.Connection, result_id: int | None, task_id: int | None) -> dict[str, Any]:
        if result_id is not None:
            row = conn.execute("SELECT * FROM results WHERE id = ?", (result_id,)).fetchone()
        else:
            row = conn.execute("SELECT * FROM results WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            raise NotFound(f"result not found for {'id' if result_id is not None else 'task'} "
                           f"{result_id if result_id is not None else task_id}")
        return _result_dict(conn, row)

    def mark_read(self, result_id: int, *, deadline: float | None = None) -> dict[str, Any]:
        """Explicit view acknowledgement. Idempotent: the first `read_at` is kept."""
        now = epoch_ms(self._clock)

        def _tx(conn: sqlite3.Connection) -> dict[str, Any]:
            conn.execute(
                "UPDATE results SET read_at = ? WHERE id = ? AND read_at IS NULL", (now, result_id)
            )
            return self._fetch(conn, result_id, None)

        return self._store.run(_tx, deadline)

    def unread_count(self) -> int:
        def _tx(conn: sqlite3.Connection) -> int:
            return int(conn.execute("SELECT COUNT(*) FROM results WHERE read_at IS NULL").fetchone()[0])

        return self._store.run(_tx)
