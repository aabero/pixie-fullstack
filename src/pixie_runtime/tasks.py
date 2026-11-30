# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Task service: create, list, get, resume (task 6.3; Requirements 8.1, 12.4, 12.7, 13.4).

Plain service over the Store; the RPC method registry (6.2) calls these methods. Every
write is one Store transaction, so a rejected request leaves nothing persisted.
"""
from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pixie_runtime.clock import Clock
from pixie_runtime.leases import task_is_repeatable
from pixie_runtime.lifecycle import BLOCKED, QUEUED, STATES, InvalidState, check_transition
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.repo import apply_transition, epoch_ms
from pixie_runtime.store import Store, StoreError

PROFILES: tuple[str, ...] = ("read-only", "workspace-write")
TASK_KINDS: tuple[str, ...] = ("chat", "cli", "scheduled", "manual")
EVENT_TASK_CREATED = "task_created"
MAX_LIST_LIMIT = 1000


class InvalidArgument(StoreError):
    """A request value is missing or malformed (INVALID_ARGUMENT{field})."""

    code = "INVALID_ARGUMENT"

    def __init__(self, field_name: str, message: str) -> None:
        super().__init__(message)
        self.field = field_name

    def details(self) -> dict[str, str]:
        return {"field": self.field}


class NotFound(StoreError):
    """The named record does not exist (NOT_FOUND)."""

    code = "NOT_FOUND"


@dataclass(frozen=True)
class TaskDefaults:
    """Per-Task defaults and limits taken from configuration."""

    timeout_s: int = 300
    max_retries: int = 3
    # Chat-created Tasks may only name a Project_Directory inside these roots (J-14).
    allowed_roots: tuple[Path, ...] = field(default_factory=tuple)

    @classmethod
    def from_config(cls, config: Any) -> TaskDefaults:
        return cls(
            timeout_s=int(config.get("worker", "timeout_seconds")),
            max_retries=int(config.get("worker", "max_retries")),
            allowed_roots=tuple(config.allowed_roots),
        )


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def task_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    out["repeatable"] = bool(out["repeatable"])
    ctx = out.get("context_json")
    out["context"] = json.loads(ctx) if ctx else None
    del out["context_json"]
    return out


class TaskService:
    def __init__(
        self,
        store: Store,
        clock: Clock,
        paths: RuntimePaths,
        defaults: TaskDefaults | None = None,
    ) -> None:
        self._store = store
        self._clock = clock
        self._paths = paths
        self._defaults = defaults or TaskDefaults()

    # -- create ---------------------------------------------------------------
    def _validate(
        self,
        *,
        kind: str,
        request: Any,
        project_dir: Any,
        profile: Any,
        timeout_s: Any,
        max_retries: Any,
    ) -> tuple[str, str, int, int]:
        """Return (request, canonical project_dir, timeout_s, max_retries) or raise."""
        if kind not in TASK_KINDS:
            raise InvalidArgument("kind", f"unknown task kind {kind!r}")
        if not isinstance(request, str) or not request.strip():
            raise InvalidArgument("request", "request is missing or empty")
        if project_dir is None or project_dir == "":
            raise InvalidArgument("project_dir", "project_dir is missing")
        if not isinstance(project_dir, str) or "\0" in project_dir or not os.path.isabs(project_dir):
            raise InvalidArgument("project_dir", "project_dir must be an absolute path")
        if profile is None or profile == "":
            raise InvalidArgument("profile", "profile is missing")
        if profile not in PROFILES:
            raise InvalidArgument("profile", f"profile must be one of {', '.join(PROFILES)}")
        real = os.path.realpath(project_dir)
        if not os.path.isdir(real):
            raise InvalidArgument("project_dir", "project_dir is not an existing directory")
        if kind == "chat":
            roots = [os.path.realpath(r) for r in self._defaults.allowed_roots]
            if not any(_within(real, r) for r in roots):
                raise InvalidArgument("project_dir", "project_dir is outside projects.allowed_roots")
        t = self._defaults.timeout_s if timeout_s is None else timeout_s
        if isinstance(t, bool) or not isinstance(t, int) or not 1 <= t <= 3600:
            raise InvalidArgument("timeout_s", "timeout_s must be an integer from 1 to 3600")
        r = self._defaults.max_retries if max_retries is None else max_retries
        if isinstance(r, bool) or not isinstance(r, int) or not 0 <= r <= 10:
            raise InvalidArgument("max_retries", "max_retries must be an integer from 0 to 10")
        return request, real, t, r

    def create(
        self,
        *,
        request: str,
        project_dir: str | None,
        profile: str | None,
        kind: str = "cli",
        conversation_id: int | None = None,
        schedule_id: int | None = None,
        context: Mapping[str, Any] | None = None,
        repeatable: bool | None = None,
        timeout_s: int | None = None,
        max_retries: int | None = None,
        deadline: float | None = None,
    ) -> dict[str, Any]:
        """Persist a queued Task and return it. Rejections persist nothing (8.1, 12.3).

        `tasks.repeatable` is derived from `leases.task_is_repeatable` (no preauthorisation and a
        read-only or workspace-write profile). The Attempt flag computed at claim time stays
        authoritative for `retry_safety`.

        Results_Location is assigned in the same transaction as the insert. A chat Task
        must name its originating Conversation (12.7).
        """
        req, real_dir, t_s, retries = self._validate(
            kind=kind,
            request=request,
            project_dir=project_dir,
            profile=profile,
            timeout_s=timeout_s,
            max_retries=max_retries,
        )
        if kind == "chat" and conversation_id is None:
            raise InvalidArgument("conversation_id", "a chat Task needs its originating Conversation")
        if context is not None and not isinstance(context, Mapping):
            raise InvalidArgument("context", "context must be an object")
        ctx_json = json.dumps(context, sort_keys=True, separators=(",", ":")) if context is not None else None
        now = epoch_ms(self._clock)
        paths = self._paths

        def _tx(conn: sqlite3.Connection) -> int:
            if conversation_id is not None:
                found = conn.execute("SELECT 1 FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
                if found is None:
                    raise InvalidArgument("conversation_id", f"conversation {conversation_id} not found")
            if schedule_id is not None:
                found = conn.execute("SELECT 1 FROM schedules WHERE id = ?", (schedule_id,)).fetchone()
                if found is None:
                    raise InvalidArgument("schedule_id", f"schedule {schedule_id} not found")
            cur = conn.execute(
                "INSERT INTO tasks(kind, request, context_json, conversation_id, schedule_id, project_dir,"
                " profile, results_dir, state, repeatable, max_retries, timeout_s, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (kind, req, ctx_json, conversation_id, schedule_id, real_dir, profile, "", QUEUED,
                 0, retries, t_s, now, now),
            )  # fmt: skip
            task_id = int(cur.lastrowid)
            # `leases.task_is_repeatable` is the single rule; an explicit False can only narrow it.
            derived = task_is_repeatable(conn, {"id": task_id, "profile": profile})
            is_repeatable = derived and repeatable is not False
            conn.execute(
                "UPDATE tasks SET results_dir = ?, repeatable = ? WHERE id = ?",
                (str(paths.results_location(str(task_id))), 1 if is_repeatable else 0, task_id),
            )
            conn.execute(
                "INSERT INTO events(ts, task_id, conversation_id, type, payload_json) VALUES (?,?,?,?,?)",
                (now, task_id, conversation_id, EVENT_TASK_CREATED,
                 json.dumps({"kind": kind, "profile": profile}, sort_keys=True, separators=(",", ":"))),
            )  # fmt: skip
            return task_id

        task_id = self._store.run(_tx, deadline)
        return self.get(task_id)

    # -- read -----------------------------------------------------------------
    def get(self, task_id: int) -> dict[str, Any]:
        def _tx(conn: sqlite3.Connection) -> dict[str, Any]:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None:
                raise NotFound(f"task {task_id} not found")
            return task_row_to_dict(row)

        return self._store.run(_tx)

    def list(
        self,
        *,
        states: Sequence[str] | None = None,
        conversation_id: int | None = None,
        limit: int = MAX_LIST_LIMIT,
    ) -> list[dict[str, Any]]:
        """Tasks newest first (highest id first). An empty list is a valid answer (13.8)."""
        if states is not None:
            bad = [s for s in states if s not in STATES]
            if bad:
                raise InvalidArgument("state", f"unknown state {bad[0]!r}")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIST_LIMIT:
            raise InvalidArgument("limit", f"limit must be an integer from 1 to {MAX_LIST_LIMIT}")
        where: list[str] = []
        args: list[Any] = []
        if states:
            where.append(f"state IN ({','.join('?' * len(states))})")
            args.extend(states)
        if conversation_id is not None:
            where.append("conversation_id = ?")
            args.append(conversation_id)
        sql = "SELECT * FROM tasks"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)

        def _tx(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            return [task_row_to_dict(r) for r in conn.execute(sql, args)]

        return self._store.run(_tx)

    # -- resume ---------------------------------------------------------------
    def resume(self, task_id: int, *, deadline: float | None = None) -> dict[str, Any]:
        """`blocked` -> `queued` (5.14). Any other State is rejected and nothing changes.

        Stub: the `retry_review` Approval gate (5.15) is added with the approvals service.
        """
        now = epoch_ms(self._clock)

        def _tx(conn: sqlite3.Connection) -> None:
            row = conn.execute("SELECT state FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None:
                raise NotFound(f"task {task_id} not found")
            current = row["state"]
            check_transition(current, QUEUED)  # terminal -> TerminalState
            if current != BLOCKED:
                raise InvalidState(current, QUEUED, f"only a blocked Task can be resumed (current: {current})")
            apply_transition(conn, task_id, QUEUED, now, payload={"reason": "operator_resume"})

        self._store.run(_tx, deadline)
        return self.get(task_id)
