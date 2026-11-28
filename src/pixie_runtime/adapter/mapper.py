# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Table-driven, total mapping of raw backend events to Application_Events (requirements 2.2 to 2.4).

Mapping never changes Task State and never raises: a supported type yields exactly one
event, an unsupported type yields `unmapped{raw_type}`, and an unparsable payload yields
`parse_failure{raw_truncated}` (at most 10,000 characters). Delivery goes through a
per-attempt ordered queue.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any

from pixie_runtime.adapter import base
from pixie_runtime.adapter.base import ApplicationEvent
from pixie_runtime.clock import Clock

# A handler receives the raw event's `params` mapping and returns (kind, payload).
Handler = Callable[[Mapping[str, Any]], tuple[str, Mapping[str, Any]]]
MappingTable = Mapping[str, Handler]


def _fixed(kind: str, *keys: str) -> Handler:
    def handler(params: Mapping[str, Any]) -> tuple[str, Mapping[str, Any]]:
        return kind, {k: params[k] for k in keys if k in params}

    return handler


# Table for the app-server JSON-RPC notifications seen in the spike (report sections 3, 5, 17b).
# Keys are wire strings only; no backend type is imported.
CODEX_APP_SERVER_TABLE: MappingTable = {
    "thread/started": _fixed(base.THREAD_STARTED, "thread"),
    "turn/started": _fixed(base.TURN_STARTED, "turn"),
    "item/agentMessage/delta": _fixed(base.MESSAGE_DELTA, "delta", "itemId"),
    "thread/tokenUsage/updated": _fixed(base.USAGE, "tokenUsage"),
    "turn/completed": _fixed(base.RESULT, "turn"),
    "error": _fixed(base.ERROR, "error", "message"),
    "item/commandExecution/requestApproval": _fixed(
        base.APPROVAL_REQUESTED, "command", "cwd", "itemId", "reason"
    ),
    "item/fileChange/requestApproval": _fixed(base.APPROVAL_REQUESTED, "itemId", "reason"),
    "serverRequest/resolved": _fixed(base.CANCEL_ACKNOWLEDGED, "requestId"),
}


def truncate_raw(raw: object, limit: int = base.RAW_PAYLOAD_LIMIT) -> str:
    """Return the raw payload as text cut to `limit` characters."""
    if isinstance(raw, bytes):
        text = raw.decode("utf-8", errors="replace")
    elif isinstance(raw, str):
        text = raw
    else:
        try:
            text = json.dumps(raw, default=repr)
        except (TypeError, ValueError):
            text = repr(raw)
    return text[:limit]


def _parse_failure(raw: object, reason: str) -> ApplicationEvent:
    return ApplicationEvent(base.PARSE_FAILURE, {"raw_truncated": truncate_raw(raw), "reason": reason})


def map_raw_event(raw: object, table: MappingTable, type_key: str = "method") -> ApplicationEvent:
    """Map one raw event. Total: always returns exactly one event, never raises."""
    try:
        message: object = raw
        if isinstance(raw, (str, bytes)):
            message = json.loads(raw)
        if not isinstance(message, Mapping):
            return _parse_failure(raw, "not an object")
        raw_type = message.get(type_key)
        if not isinstance(raw_type, str) or not raw_type:
            return _parse_failure(raw, f"missing {type_key}")
        params = message.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, Mapping):
            return _parse_failure(raw, "params is not an object")
        handler = table.get(raw_type)
        if handler is None:
            return ApplicationEvent(base.UNMAPPED, {"raw_type": raw_type})
        kind, payload = handler(params)
        return ApplicationEvent(kind, dict(payload))
    except Exception as exc:  # malformed JSON, handler failure: record and continue (2.4)
        return _parse_failure(raw, type(exc).__name__)


class AttemptEventQueue:
    """Per-attempt ordered delivery. `push` maps and enqueues in receipt order; the consumer
    reads in the same order. The receipt time comes from the injected Clock so the 1 s
    deadline (requirement 2.2) can be checked with `delivery_lag`."""

    _END = object()

    def __init__(self, table: MappingTable, clock: Clock, type_key: str = "method") -> None:
        self._table = table
        self._clock = clock
        self._type_key = type_key
        self._queue: asyncio.Queue[Any] = asyncio.Queue()
        self._seq = 0
        self._closed = False

    def push(self, raw: object) -> ApplicationEvent:
        if self._closed:
            raise RuntimeError("attempt event queue is closed")
        mapped = map_raw_event(raw, self._table, self._type_key)
        event = ApplicationEvent(mapped.kind, mapped.payload, self._seq, self._clock.monotonic())
        self._seq += 1
        self._queue.put_nowait(event)
        return event

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._queue.put_nowait(self._END)

    def delivery_lag(self, event: ApplicationEvent) -> float:
        """Seconds between receipt and now, by the injected Clock."""
        assert event.received_at is not None
        return self._clock.monotonic() - event.received_at

    async def events(self) -> AsyncIterator[ApplicationEvent]:
        while True:
            item = await self._queue.get()
            if item is self._END:
                return
            yield item
