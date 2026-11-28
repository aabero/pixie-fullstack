# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Repository functions over the Store. Task State changes live here (requirements 4.4, 4.6)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from pixie_runtime.clock import Clock
from pixie_runtime.lifecycle import TERMINAL_STATES, check_transition
from pixie_runtime.store import Store, StoreError

EVENT_STATE_CHANGED = "state_changed"
EVENT_CREDENTIAL_LEAK_BLOCKED = "credential_leak_blocked"


class TaskNotFound(StoreError):
    """No Task has the given identifier (NOT_FOUND)."""

    code = "NOT_FOUND"


def epoch_ms(clock: Clock) -> int:
    return int(clock.now().timestamp() * 1000)


def apply_transition(
    conn: sqlite3.Connection,
    task_id: int,
    requested: str,
    now_ms: int,
    *,
    attempt_id: int | None = None,
    error_category: str | None = None,
    error_message: str | None = None,
    payload: dict[str, Any] | None = None,
) -> int:
    """Move a Task to `requested` and append its `state_changed` Event. Returns the Event id.

    Must run inside an open Store transaction (use `Store.run`), so the State change and the
    Event commit together or not at all. The lifecycle check runs before any write: a
    rejected transition raises `InvalidState` or `TerminalState` and writes nothing.
    `error_category` and `error_message` are written only when given.
    """
    row = conn.execute("SELECT state, conversation_id FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        raise TaskNotFound(f"task {task_id} not found")
    current = row["state"]
    check_transition(current, requested)

    sets = ["state = ?", "updated_at = ?"]
    args: list[Any] = [requested, now_ms]
    if requested in TERMINAL_STATES:
        sets.append("finished_at = ?")
        args.append(now_ms)
    if error_category is not None:
        sets.append("error_category = ?")
        args.append(error_category)
    if error_message is not None:
        sets.append("error_message = ?")
        args.append(error_message)
    conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?", (*args, task_id))

    body: dict[str, Any] = dict(payload or {})
    body["from"] = current
    body["to"] = requested
    cur = conn.execute(
        "INSERT INTO events(ts, task_id, attempt_id, conversation_id, type, payload_json)"
        " VALUES (?,?,?,?,?,?)",
        (
            now_ms,
            task_id,
            attempt_id,
            row["conversation_id"],
            EVENT_STATE_CHANGED,
            json.dumps(body, sort_keys=True, separators=(",", ":")),
        ),
    )
    return int(cur.lastrowid)


def record_credential_leak_blocked(
    store: Store,
    clock: Clock,
    sink: str,
    keys: tuple[str, ...] = (),
    *,
    task_id: int | None = None,
    attempt_id: int | None = None,
    conversation_id: int | None = None,
    deadline: float | None = None,
) -> int:
    """Record a `credential_leak_blocked` Event. The payload holds the sink and key names only."""
    now_ms = epoch_ms(clock)
    body = json.dumps({"sink": sink, "keys": list(keys)}, sort_keys=True, separators=(",", ":"))

    def _insert(conn: sqlite3.Connection) -> int:
        cur = conn.execute(
            "INSERT INTO events(ts, task_id, attempt_id, conversation_id, type, payload_json)"
            " VALUES (?,?,?,?,?,?)",
            (now_ms, task_id, attempt_id, conversation_id, EVENT_CREDENTIAL_LEAK_BLOCKED, body),
        )
        return int(cur.lastrowid)

    return store.run(_insert, deadline)


def transition_task(
    store: Store,
    clock: Clock,
    task_id: int,
    requested: str,
    *,
    attempt_id: int | None = None,
    error_category: str | None = None,
    error_message: str | None = None,
    payload: dict[str, Any] | None = None,
    deadline: float | None = None,
) -> int:
    """Blocking: change a Task's State and record the Event in one Store transaction."""
    now_ms = epoch_ms(clock)
    return store.run(
        lambda conn: apply_transition(
            conn,
            task_id,
            requested,
            now_ms,
            attempt_id=attempt_id,
            error_category=error_category,
            error_message=error_message,
            payload=payload,
        ),
        deadline,
    )
