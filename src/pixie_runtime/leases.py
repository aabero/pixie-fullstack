# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Attempt claims, leases and attempt bookkeeping (task 6.5; Requirements 7.1, 7.2, 7.9, 2.5, 2.11).
Every function takes the open connection of a Store transaction (use `Store.run`), so the
caller decides what commits together. Claiming inserts the Attempt and moves the Task
`queued -> running` in one transaction (design, "Worker, leases, timeout").
"""
from __future__ import annotations
import hashlib
import json
import sqlite3
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Any
from pixie_runtime.adapter.base import BackendRefs
from pixie_runtime.lifecycle import RUNNING
from pixie_runtime.repo import apply_transition
GATE_AUTH_REQUIRED = "auth_required"
GATE_FAULT = "fault"
ACTIVE_ATTEMPT_STATES = ("claimed", "running", "awaiting_approval")
EVENT_ATTEMPT_STARTED = "attempt_started"
EVENT_ATTEMPT_ENDED = "attempt_ended"
EVENT_EXTERNAL_ACTION_BEGIN = "external_action_begin"
SAFE = "safe"
REVIEW_REQUIRED = "review_required"
class LeaseLost(Exception):
    """A heartbeat found no active Attempt row to extend."""
@dataclass(frozen=True, slots=True)
class ClaimedAttempt:
    attempt_id: int
    seq: int
    task: dict[str, Any]
    repeatable: bool
    lease_expires_at: int
def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))
def insert_event(
    conn: sqlite3.Connection,
    now_ms: int,
    task_id: int | None,
    attempt_id: int | None,
    type_: str,
    payload: Any = None,
) -> int:
    cur = conn.execute(
        "INSERT INTO events(ts, task_id, attempt_id, conversation_id, type, payload_json)"
        " VALUES (?,?,?,(SELECT conversation_id FROM tasks WHERE id = ?),?,?)",
        (now_ms, task_id, attempt_id, task_id, type_, _json(payload) if payload is not None else None),
    )
    return int(cur.lastrowid)
# ---- gates -----------------------------------------------------------------------------
def gate_set(conn: sqlite3.Connection, key: str) -> bool:
    row = conn.execute("SELECT value FROM runtime_state WHERE key = ?", (key,)).fetchone()
    return row is not None and row["value"] not in (None, "", "0")
def set_gate(conn: sqlite3.Connection, key: str, value: bool, detail: str = "1") -> None:
    if value:
        conn.execute(
            "INSERT INTO runtime_state(key, value) VALUES (?,?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, detail),
        )
    else:
        conn.execute("DELETE FROM runtime_state WHERE key = ?", (key,))
# ---- repeatability and the shared retry-safety decision ---------------------------------
def has_external_action(conn: sqlite3.Connection, task_id: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM events WHERE task_id = ? AND type = ? LIMIT 1", (task_id, EVENT_EXTERNAL_ACTION_BEGIN)
    ).fetchone()
    return row is not None
def task_is_repeatable(conn: sqlite3.Connection, task: sqlite3.Row | dict[str, Any]) -> bool:
    """Design: repeatable when the Task has no preauthorisation and its profile is read-only or
    workspace-write (Network is off in both). The stored `tasks.repeatable` flag is not consulted."""
    if task["profile"] not in ("read-only", "workspace-write"):
        return False
    row = conn.execute(
        "SELECT 1 FROM preauthorizations WHERE scope_task_id IS NULL OR scope_task_id = ? LIMIT 1", (task["id"],)
    ).fetchone()
    return row is None
def retry_safety(conn: sqlite3.Connection, task_id: int, attempt_id: int) -> str:
    """`safe` or `review_required` (design, "One retry-safety decision"). Task 10.x may move this to
    `recovery.py`; the rule stays: any recorded `external_action_begin` or a non-repeatable Attempt
    requires review."""
    row = conn.execute("SELECT repeatable FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
    if row is None or not row["repeatable"] or has_external_action(conn, task_id):
        return REVIEW_REQUIRED
    return SAFE
def create_retry_review(conn: sqlite3.Connection, task_id: int, attempt_id: int, now_ms: int) -> int:
    """Insert the `retry_review` Approval naming the recorded operations (7.6)."""
    ops: list[Any] = []
    for r in conn.execute(
        "SELECT payload_json FROM events WHERE task_id = ? AND type = ? ORDER BY id",
        (task_id, EVENT_EXTERNAL_ACTION_BEGIN),
    ):
        body = json.loads(r["payload_json"]) if r["payload_json"] else {}
        ops.append({"operation_hash": body.get("operation_hash"), "source": body.get("source")})
    operation = {"kind": "retry_review", "target": f"task:{task_id}", "params": {"operations": ops}}
    canonical = _json(operation)
    cur = conn.execute(
        "INSERT INTO approvals(task_id, attempt_id, kind, operation_json, operation_hash, status, created_at)"
        " VALUES (?,?,?,?,?,'pending',?)",
        (task_id, attempt_id, "retry_review", canonical, hashlib.sha256(canonical.encode()).hexdigest(), now_ms),
    )
    return int(cur.lastrowid)
# ---- claim ------------------------------------------------------------------------------
def claim_next(
    conn: sqlite3.Connection,
    *,
    instance_id: str,
    now_ms: int,
    lease_ms: int,
    model: str | None,
    reasoning_effort: str | None,
    backend_kind: str | None,
    skip_task_ids: Collection[int] = (),
    resumes: Callable[[sqlite3.Connection, int], int | None] | None = None,
) -> ClaimedAttempt | None:
    """Claim the oldest queued Task, or return None. No claim while a gate is set, while any Task is
    `awaiting_approval` (slot rule 8.15), or while an Attempt is active (7.1)."""
    if gate_set(conn, GATE_AUTH_REQUIRED) or gate_set(conn, GATE_FAULT):
        return None
    if conn.execute("SELECT 1 FROM tasks WHERE state = 'awaiting_approval' LIMIT 1").fetchone():
        return None
    marks = ",".join("?" * len(ACTIVE_ATTEMPT_STATES))
    if conn.execute(f"SELECT 1 FROM attempts WHERE state IN ({marks}) LIMIT 1", ACTIVE_ATTEMPT_STATES).fetchone():
        return None
    skip = list(skip_task_ids)
    sql = "SELECT * FROM tasks WHERE state = 'queued'"
    if skip:
        sql += f" AND id NOT IN ({','.join('?' * len(skip))})"
    sql += " ORDER BY created_at, id LIMIT 1"
    task = conn.execute(sql, skip).fetchone()
    if task is None:
        return None
    task_id = int(task["id"])
    seq = int(conn.execute("SELECT COALESCE(MAX(seq),0)+1 FROM attempts WHERE task_id = ?", (task_id,)).fetchone()[0])
    repeatable = task_is_repeatable(conn, task) and not has_external_action(conn, task_id)
    lease = now_ms + lease_ms
    cur = conn.execute(
        "INSERT INTO attempts(task_id, seq, instance_id, state, lease_expires_at, heartbeat_at, started_at,"
        " backend_kind, model, reasoning_effort, budget_ms, active_ms, repeatable, resumes_attempt_id)"
        " VALUES (?,?,?,'claimed',?,?,?,?,?,?,?,0,?,?)",
        (task_id, seq, instance_id, lease, now_ms, now_ms, backend_kind, model, reasoning_effort,
         int(task["timeout_s"]) * 1000, 1 if repeatable else 0,
         resumes(conn, task_id) if resumes else None),
    )  # fmt: skip
    attempt_id = int(cur.lastrowid)
    apply_transition(conn, task_id, RUNNING, now_ms, attempt_id=attempt_id, payload={"reason": "claimed"})
    insert_event(
        conn, now_ms, task_id, attempt_id, EVENT_ATTEMPT_STARTED,
        {"seq": seq, "instance_id": instance_id, "model": model, "reasoning_effort": reasoning_effort},
    )  # fmt: skip
    return ClaimedAttempt(attempt_id, seq, dict(task), repeatable, lease)
# ---- heartbeat ---------------------------------------------------------------------------
def extend_lease(conn: sqlite3.Connection, attempt_id: int, now_ms: int, lease_ms: int) -> int:
    """Set the lease to now + lease_ms and record the heartbeat. Raises LeaseLost when the Attempt
    is no longer active."""
    marks = ",".join("?" * len(ACTIVE_ATTEMPT_STATES))
    cur = conn.execute(
        f"UPDATE attempts SET lease_expires_at = ?, heartbeat_at = ? WHERE id = ? AND state IN ({marks})",
        (now_ms + lease_ms, now_ms, attempt_id, *ACTIVE_ATTEMPT_STATES),
    )
    if cur.rowcount != 1:
        raise LeaseLost(f"attempt {attempt_id} is not active")
    return now_ms + lease_ms
# ---- attempt bookkeeping -----------------------------------------------------------------
def mark_attempt_running(conn: sqlite3.Connection, attempt_id: int) -> None:
    conn.execute("UPDATE attempts SET state = 'running' WHERE id = ? AND state = 'claimed'", (attempt_id,))
def record_refs(conn: sqlite3.Connection, attempt_id: int, refs: BackendRefs, now_ms: int) -> None:
    """Write-ahead thread/turn mapping (2.5): update the Attempt and append the turn history."""
    sets, args = [], []
    for column, value in (
        ("codex_thread_ref", refs.thread_ref),
        ("codex_turn_ref", refs.turn_ref),
        ("backend_pid", refs.pid),
        ("backend_pid_start", refs.pid_start),
    ):
        if value is not None:
            sets.append(f"{column} = ?")
            args.append(value)
    if sets:
        cur = conn.execute(f"UPDATE attempts SET {', '.join(sets)} WHERE id = ?", (*args, attempt_id))
        if cur.rowcount != 1:
            raise LeaseLost(f"attempt {attempt_id} not found")
    if refs.turn_ref is not None:
        conn.execute(
            "INSERT INTO attempt_turns(attempt_id, thread_ref, turn_ref, started_at) VALUES (?,?,?,?)",
            (attempt_id, refs.thread_ref, refs.turn_ref, now_ms),
        )
def end_attempt(
    conn: sqlite3.Connection,
    task_id: int,
    attempt_id: int,
    now_ms: int,
    *,
    outcome: str,
    state: str = "finished",
    error_category: str | None = None,
    shutdown: bool = False,
) -> None:
    conn.execute(
        "UPDATE attempts SET state = ?, outcome = ?, error_category = ?, ended_at = ?, shutdown = ?"
        " WHERE id = ?",
        (state, outcome, error_category, now_ms, 1 if shutdown else 0, attempt_id),
    )
    insert_event(conn, now_ms, task_id, attempt_id, EVENT_ATTEMPT_ENDED,
                 {"outcome": outcome, "error_category": error_category})  # fmt: skip
