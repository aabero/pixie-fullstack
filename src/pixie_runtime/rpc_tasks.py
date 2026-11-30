# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""RPC methods `tasks.*`, `results.*` and `approvals.list` (task 6.7; Requirements 13.1 to 13.6, 10.3).

Thin handlers over TaskService and ResultService. Domain errors become protocol errors with
their design codes; everything else falls through to the server's generic mapping. Mutating
handlers pass `ctx.deadline` to the Store so a late commit rolls back (12.3). Blocking Store
calls run in a worker thread so the event loop stays free.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pixie_runtime import protocol
from pixie_runtime.lifecycle import LifecycleError
from pixie_runtime.protocol import ProtocolError
from pixie_runtime.results import ResultService
from pixie_runtime.store import StoreError
from pixie_runtime.tasks import InvalidArgument, NotFound, TaskDefaults, TaskService

if TYPE_CHECKING:
    from pixie_runtime.runtime import Runtime
    from pixie_runtime.server import RequestContext, RpcServer

SHOW_EVENT_LIMIT = 50
APPROVAL_STATUSES = ("pending", "granted", "denied", "withdrawn")


def _translate(exc: Exception) -> ProtocolError | None:
    """Map a domain error to its protocol error, or None to leave it to the server."""
    if isinstance(exc, InvalidArgument):
        return ProtocolError(protocol.INVALID_ARGUMENT, str(exc), field=exc.field)
    if isinstance(exc, NotFound):
        return ProtocolError(protocol.NOT_FOUND, str(exc))
    if isinstance(exc, LifecycleError):
        return ProtocolError(exc.code, str(exc), **exc.details())
    if isinstance(exc, StoreError) and getattr(exc, "code", None) == protocol.NOT_FOUND:
        return ProtocolError(protocol.NOT_FOUND, str(exc))
    return None


async def _blocking(fn: Callable[[], Any]) -> Any:
    try:
        return await asyncio.to_thread(fn)
    except Exception as exc:
        mapped = _translate(exc)
        if mapped is None:
            raise
        raise mapped from None


def _int_param(params: dict[str, Any], name: str, *, required: bool = True) -> int | None:
    value = params.get(name)
    if value is None:
        if required:
            raise ProtocolError(protocol.INVALID_ARGUMENT, f"{name} is missing", field=name)
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProtocolError(protocol.INVALID_ARGUMENT, f"{name} must be an integer", field=name)
    return value


def register_task_methods(server: RpcServer, runtime: Runtime) -> None:
    """Register the task, result and approval read/submit methods. Needs `runtime.store`."""
    store = runtime.store
    config = runtime.config
    assert store is not None and config is not None
    tasks = TaskService(store, runtime.clock, runtime.paths, TaskDefaults.from_config(config))
    results = ResultService(store, runtime.clock)

    async def tasks_list(_ctx: RequestContext, params: dict[str, Any]) -> list[dict[str, Any]]:
        states = params.get("states")
        if states is not None and (not isinstance(states, list) or not all(isinstance(s, str) for s in states)):
            raise ProtocolError(protocol.INVALID_ARGUMENT, "states must be a list of names", field="state")
        conv = _int_param(params, "conversation_id", required=False)
        kwargs: dict[str, Any] = {"states": states, "conversation_id": conv}
        if "limit" in params:
            kwargs["limit"] = params["limit"]
        return await _blocking(lambda: tasks.list(**kwargs))

    async def tasks_get(_ctx: RequestContext, params: dict[str, Any]) -> dict[str, Any]:
        task_id = _int_param(params, "task_id")
        assert task_id is not None

        def read() -> dict[str, Any]:
            task = tasks.get(task_id)

            def extras(conn: sqlite3.Connection) -> dict[str, Any]:
                attempts = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT id, seq, state, outcome, error_category, started_at, ended_at, active_ms,"
                        " model, reasoning_effort FROM attempts WHERE task_id = ? ORDER BY seq",
                        (task_id,),
                    )
                ]
                events = [
                    {**dict(r), "payload": json.loads(r["payload_json"]) if r["payload_json"] else None}
                    for r in conn.execute(
                        "SELECT id, ts, attempt_id, type, payload_json FROM events WHERE task_id = ?"
                        " ORDER BY id DESC LIMIT ?",
                        (task_id, SHOW_EVENT_LIMIT),
                    )
                ]
                for e in events:
                    del e["payload_json"]
                events.reverse()
                pending = conn.execute(
                    "SELECT COUNT(*) FROM approvals WHERE task_id = ? AND status = 'pending'", (task_id,)
                ).fetchone()[0]
                return {"attempts": attempts, "events": events, "pending_approvals": int(pending)}

            out = dict(task)
            out.update(store.run(extras))
            try:
                out["result"] = results.get(task_id=task_id)
            except NotFound:
                out["result"] = None
            return out

        return await _blocking(read)

    async def tasks_submit(ctx: RequestContext, params: dict[str, Any]) -> dict[str, Any]:
        project_dir = params.get("project_dir")
        if project_dir in (None, "") and config.project_default is not None:
            project_dir = str(config.project_default)
        context = params.get("context")
        return await _blocking(
            lambda: tasks.create(
                request=params.get("request"),  # type: ignore[arg-type]
                project_dir=project_dir,
                profile=params.get("profile"),
                kind="cli",
                context=context,
                timeout_s=params.get("timeout_s"),
                max_retries=params.get("max_retries"),
                deadline=ctx.deadline,
            )
        )

    async def results_list(_ctx: RequestContext, params: dict[str, Any]) -> list[dict[str, Any]]:
        kwargs: dict[str, Any] = {"unread_only": bool(params.get("unread_only", False))}
        if "limit" in params:
            kwargs["limit"] = params["limit"]
        return await _blocking(lambda: results.list(**kwargs))

    async def results_get(_ctx: RequestContext, params: dict[str, Any]) -> dict[str, Any]:
        result_id = _int_param(params, "result_id", required=False)
        task_id = _int_param(params, "task_id", required=False)
        return await _blocking(lambda: results.get(result_id, task_id=task_id))

    async def results_mark_read(ctx: RequestContext, params: dict[str, Any]) -> dict[str, Any]:
        result_id = _int_param(params, "result_id")
        return await _blocking(lambda: results.mark_read(result_id, deadline=ctx.deadline))  # type: ignore[arg-type]

    async def approvals_list(_ctx: RequestContext, params: dict[str, Any]) -> list[dict[str, Any]]:
        status = params.get("status", "pending")
        if status is not None and status not in APPROVAL_STATUSES:
            raise ProtocolError(protocol.INVALID_ARGUMENT, "unknown approval status", field="status")

        def read() -> list[dict[str, Any]]:
            def tx(conn: sqlite3.Connection) -> list[dict[str, Any]]:
                sql = "SELECT * FROM approvals"
                args: tuple[Any, ...] = ()
                if status is not None:
                    sql += " WHERE status = ?"
                    args = (status,)
                sql += " ORDER BY id DESC"
                out = []
                for r in conn.execute(sql, args):
                    row = dict(r)
                    row["operation"] = json.loads(row.pop("operation_json"))
                    out.append(row)
                return out

            return store.run(tx)

        return await _blocking(read)

    server.register("tasks.list", tasks_list)
    server.register("tasks.get", tasks_get)
    server.register("tasks.submit", tasks_submit, mutating=True)
    server.register("results.list", results_list)
    server.register("results.get", results_get)
    server.register("results.mark_read", results_mark_read, mutating=True)
    server.register("approvals.list", approvals_list)


def attach_task_methods(runtime: Runtime) -> None:
    """Register the methods once the Store is open (a startup step). Call after `server.attach`."""
    runtime.add_startup_step(lambda rt: register_task_methods(rt.rpc_server, rt))
