# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""The single client interface to the Runtime (Requirements 10.5, 20.1 to 20.4).

Chat_Client, Task_CLI and the Doctor_Script use only this module. It speaks the NDJSON
protocol over the Runtime socket, never touches the Store, and reports a stopped or
unreachable Runtime as `RuntimeUnavailable` within `connect_timeout` (5 s by default).
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
from collections.abc import Mapping
from typing import Any

from pixie_runtime import protocol
from pixie_runtime.paths import RuntimePaths


class RpcError(Exception):
    """An error returned by the Runtime (`code` is one of the design's error codes)."""

    def __init__(self, code: str, message: str = "", data: Mapping[str, Any] | None = None) -> None:
        self.code = code
        self.message = message or code
        self.data = dict(data or {})
        super().__init__(f"{code}: {self.message}")


class RuntimeUnavailable(RpcError):
    """The Runtime is stopped, unreachable, or the connection was lost (10.5, 11.2)."""

    def __init__(self, message: str = "Runtime unavailable") -> None:
        super().__init__(protocol.RUNTIME_UNAVAILABLE, message)


class RuntimeClient:
    def __init__(
        self,
        client_type: str,
        paths: RuntimePaths | None = None,
        *,
        connect_timeout: float = protocol.CONNECT_TIMEOUT_S,
    ) -> None:
        self._client_type = client_type
        self._paths = paths or RuntimePaths.resolve()
        self._connect_timeout = connect_timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._read_task: asyncio.Task[None] | None = None
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._ids = itertools.count(1)
        self._events: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self._closed = False
        self.hello: dict[str, Any] = {}

    # -- connection ---------------------------------------------------------------

    async def connect(self) -> dict[str, Any]:
        """Connect and complete `hello` within `connect_timeout`. Returns the hello result."""
        try:
            async with asyncio.timeout(self._connect_timeout):
                self._reader, self._writer = await asyncio.open_unix_connection(
                    str(self._paths.socket_file), limit=protocol.MAX_LINE_BYTES
                )
                self._read_task = asyncio.create_task(self._read_loop())
                self.hello = await self._call(
                    protocol.HELLO, {"client_type": self._client_type, "protocol": protocol.PROTOCOL_VERSION}, None
                )
        except RuntimeUnavailable:
            await self.close()
            raise
        except RpcError:
            await self.close()
            raise
        except (TimeoutError, OSError):
            await self.close()
            raise RuntimeUnavailable("Runtime unavailable: cannot connect to the Runtime socket") from None
        return self.hello

    async def close(self) -> None:
        self._closed = True
        if self._read_task is not None:
            self._read_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._read_task
            self._read_task = None
        if self._writer is not None:
            self._writer.close()
            with contextlib.suppress(Exception):
                await self._writer.wait_closed()
            self._writer = None
        self._fail_pending(RuntimeUnavailable("connection closed"))
        self._events.put_nowait(None)

    async def __aenter__(self) -> RuntimeClient:
        await self.connect()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    # -- calls -----------------------------------------------------------------

    async def call(self, method: str, params: Mapping[str, Any] | None = None, *, timeout: float | None = None) -> Any:
        """Call `method` and return its result. Raises RpcError or RuntimeUnavailable."""
        return await self._call(method, dict(params or {}), timeout)

    async def _call(self, method: str, params: dict[str, Any], timeout: float | None) -> Any:
        if self._writer is None or self._closed:
            raise RuntimeUnavailable("not connected to the Runtime")
        req_id = next(self._ids)
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        try:
            self._writer.write(protocol.encode(protocol.request(req_id, method, params)))
            await self._writer.drain()
            if timeout is None:
                return await fut
            try:
                return await asyncio.wait_for(fut, timeout)
            except TimeoutError:
                raise RuntimeUnavailable(f"no answer to {method} within {timeout:g} s") from None
        except (ConnectionError, OSError):
            raise RuntimeUnavailable("connection to the Runtime was lost") from None
        finally:
            self._pending.pop(req_id, None)

    async def next_event(self) -> dict[str, Any] | None:
        """Next pushed `{event, data}` after `events.subscribe`; None once the client is closed."""
        item = await self._events.get()
        if item is None:
            self._events.put_nowait(None)  # keep returning None
        return item

    # -- reader ----------------------------------------------------------------

    async def _read_loop(self) -> None:
        assert self._reader is not None
        try:
            while True:
                line = await self._reader.readline()
                if not line:
                    break
                try:
                    msg = protocol.decode(line)
                except protocol.ProtocolError:
                    continue
                if "event" in msg:
                    self._events.put_nowait({"event": msg["event"], "data": msg.get("data")})
                    continue
                fut = self._pending.get(msg.get("id"))  # type: ignore[arg-type]
                if fut is None or fut.done():
                    continue
                err = msg.get("error")
                if err is not None:
                    fut.set_exception(RpcError(err.get("code", ""), err.get("message", ""), err.get("data")))
                else:
                    fut.set_result(msg.get("result"))
        except (ConnectionError, OSError, ValueError):
            pass
        finally:
            self._closed = True
            self._fail_pending(RuntimeUnavailable("connection to the Runtime was lost"))
            self._events.put_nowait(None)

    def _fail_pending(self, exc: Exception) -> None:
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()


def call_once(
    client_type: str,
    method: str,
    params: Mapping[str, Any] | None = None,
    *,
    paths: RuntimePaths | None = None,
    connect_timeout: float = protocol.CONNECT_TIMEOUT_S,
    timeout: float | None = None,
) -> Any:
    """Blocking helper for one-shot callers (Task_CLI, Doctor_Script): connect, call, close."""

    async def run() -> Any:
        async with RuntimeClient(client_type, paths, connect_timeout=connect_timeout) as client:
            return await client.call(method, params, timeout=timeout)

    return asyncio.run(run())
