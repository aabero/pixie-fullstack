# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""RPC server on a Unix socket (Requirements 10.1, 10.2, 10.5, 12.3, 20.1 to 20.4, 20.7).

The socket directory is 0700 and the socket 0600. Every accepted connection is checked
with `SO_PEERCRED`; a different uid is closed at once and nothing it sent is read. Methods
are registered in a registry (`register`) so later services (tasks, results, conversations,
approvals, schedules) plug in without touching the transport. Mutating methods receive a
commit deadline (`RequestContext.deadline`, on the Clock's monotonic scale) that the Store
checks immediately before COMMIT.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
import sqlite3
import stat
import struct
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from itertools import count
from typing import TYPE_CHECKING, Any

from pixie_runtime import __version__, protocol
from pixie_runtime.clock import Clock, SystemClock
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.protocol import ProtocolError
from pixie_runtime.store import CommitDeadlineExceeded, StoreError

if TYPE_CHECKING:
    from pixie_runtime.redaction import Redactor
    from pixie_runtime.runtime import Runtime

log = logging.getLogger(__name__)

Handler = Callable[["RequestContext", dict[str, Any]], Awaitable[Any]]


@dataclass(eq=False)
class Session:
    """One client connection."""

    id: int
    writer: asyncio.StreamWriter
    client_type: str | None = None
    subscriptions: set[str] | None = None  # None: not subscribed; empty set: all events
    _write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    closed: bool = False


@dataclass(frozen=True)
class RequestContext:
    server: RpcServer
    session: Session
    method: str
    deadline: float | None  # Clock.monotonic() value for mutating methods, else None

    @property
    def client_type(self) -> str:
        """`chat`, `cli` or `doctor`; recorded on Approval answers (8.5)."""
        return self.session.client_type or ""


@dataclass(frozen=True)
class _Registration:
    handler: Handler
    mutating: bool


class RpcServer:
    def __init__(
        self,
        paths: RuntimePaths,
        clock: Clock | None = None,
        *,
        deadline_fn: Callable[[float], float] | None = None,
        commit_deadline_s: float = protocol.COMMIT_DEADLINE_S,
        expected_uid: int | None = None,
        redactor: Redactor | None = None,
    ) -> None:
        self._paths = paths
        self._clock = clock or SystemClock()
        self._deadline_fn = deadline_fn or (lambda seconds: self._clock.monotonic() + seconds)
        self._commit_deadline_s = commit_deadline_s
        self._uid = os.getuid() if expected_uid is None else expected_uid
        self._redactor = redactor
        self._methods: dict[str, _Registration] = {}
        self._sessions: dict[int, Session] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._ids = count(1)
        self._sock: socket.socket | None = None
        self._server: asyncio.AbstractServer | None = None
        self.hello_extra: Callable[[], dict[str, Any]] = dict

    # -- registry --------------------------------------------------------------

    def register(self, method: str, handler: Handler, *, mutating: bool = False) -> None:
        """Register `namespace.method`. Voice namespaces can never be registered (20.7)."""
        if "." not in method or protocol.is_unsupported_namespace(method):
            raise ValueError(f"cannot register method {method!r}")
        if method in self._methods or method in _BUILTIN or method == protocol.HELLO:
            raise ValueError(f"method {method!r} is already registered")
        self._methods[method] = _Registration(handler, mutating)

    @property
    def methods(self) -> frozenset[str]:
        return frozenset(self._methods) | frozenset(_BUILTIN)

    # -- socket lifecycle ------------------------------------------------------

    def bind(self) -> None:
        """Create the 0700 directory and the 0600 listening socket (10.1). Synchronous."""
        if self._sock is not None:
            return
        run_dir = self._paths.run_dir
        run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(run_dir, 0o700)
        path = self._paths.socket_file
        if path.is_symlink() or (path.exists() and not stat.S_ISSOCK(path.stat().st_mode)):
            raise RuntimeError(f"{path} exists and is not a socket")
        with contextlib.suppress(FileNotFoundError):
            path.unlink()  # a stale socket; the instance lock guarantees no live Runtime
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o177)
        try:
            sock.bind(str(path))
        except BaseException:
            sock.close()
            raise
        finally:
            os.umask(old_umask)
        os.chmod(path, 0o600)
        sock.listen(64)
        sock.setblocking(False)
        self._sock = sock

    async def start(self) -> None:
        """Start accepting connections on the bound socket."""
        self.bind()
        if self._server is None:
            self._server = await asyncio.start_unix_server(
                self._on_connect, sock=self._sock, limit=protocol.MAX_LINE_BYTES
            )

    async def stop(self) -> None:
        """Stop accepting, close sessions, cancel in-flight handlers, remove the socket."""
        server, self._server = self._server, None
        if server is not None:
            server.close()  # stop accepting; wait_closed below also waits for live connections
        for session in list(self._sessions.values()):
            await self._close_session(session)
        pending = list(self._tasks)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        if server is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(server.wait_closed(), 2.0)
        self.close_socket()

    def close_socket(self) -> None:
        """Synchronous, idempotent: close the listening socket and unlink its path."""
        if self._sock is not None:
            with contextlib.suppress(OSError):
                self._sock.close()
            self._sock = None
            with contextlib.suppress(FileNotFoundError, OSError):
                self._paths.socket_file.unlink()

    # -- push events -----------------------------------------------------------

    async def publish(self, name: str, data: Any) -> int:
        """Push `{event, data}` to every subscribed session. Returns how many received it."""
        sent = 0
        for session in list(self._sessions.values()):
            subs = session.subscriptions
            if subs is None or (subs and name not in subs):
                continue
            if await self._send(session, protocol.event(name, data)):
                sent += 1
        return sent

    # -- connection handling ---------------------------------------------------

    def _peer_uid(self, writer: asyncio.StreamWriter) -> int | None:
        sock = writer.get_extra_info("socket")
        if sock is None:
            return None
        try:
            raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            _pid, uid, _gid = struct.unpack("3i", raw)
        except (OSError, struct.error):
            return None
        return uid

    async def _on_connect(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._peer_uid(writer) != self._uid:
            # Foreign or unverifiable peer: close immediately and read nothing (10.2).
            writer.transport.abort()
            return
        session = Session(next(self._ids), writer)
        self._sessions[session.id] = session
        try:
            await self._read_loop(session, reader)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            # Disconnecting never cancels accepted work (10.4): handlers keep running and
            # their responses are dropped.
            await self._close_session(session)

    async def _read_loop(self, session: Session, reader: asyncio.StreamReader) -> None:
        while not session.closed:
            try:
                line = await reader.readline()
            except (ValueError, asyncio.LimitOverrunError):
                await self._send(
                    session,
                    protocol.fail(None, ProtocolError(protocol.INVALID_ARGUMENT, "message too large", field="message")),
                )
                return
            if not line:
                return
            if not line.strip():
                continue
            req_id: Any = None
            try:
                msg = protocol.decode(line)
                req_id = msg.get("id")
                method = msg.get("method")
                params = msg.get("params", {})
                if not isinstance(req_id, (int, str)) or isinstance(req_id, bool):
                    raise ProtocolError(protocol.INVALID_ARGUMENT, "id must be an integer or string", field="id")
                if not isinstance(method, str) or not method:
                    raise ProtocolError(protocol.INVALID_ARGUMENT, "method must be a string", field="method")
                if not isinstance(params, dict):
                    raise ProtocolError(protocol.INVALID_ARGUMENT, "params must be an object", field="params")
            except ProtocolError as exc:
                await self._send(session, protocol.fail(req_id if isinstance(req_id, (int, str)) else None, exc))
                continue
            if method == protocol.HELLO:
                await self._send(session, await self._respond(self._hello, session, req_id, params))
                continue
            if session.client_type is None:
                await self._send(
                    session,
                    protocol.fail(
                        req_id,
                        ProtocolError(
                            protocol.INVALID_STATE, "hello required first", current="no_hello", requested=method
                        ),
                    ),
                )
                continue
            task = asyncio.create_task(self._run_request(session, req_id, method, params))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _respond(self, fn: Callable[..., Any], session: Session, req_id: Any, params: dict[str, Any]) -> Any:
        try:
            return protocol.ok(req_id, fn(session, params))
        except ProtocolError as exc:
            return protocol.fail(req_id, exc)

    def _hello(self, session: Session, params: dict[str, Any]) -> dict[str, Any]:
        client_type = params.get("client_type")
        if client_type not in protocol.CLIENT_TYPES:
            raise ProtocolError(protocol.INVALID_ARGUMENT, "unknown client_type", field="client_type")
        if params.get("protocol", protocol.PROTOCOL_VERSION) != protocol.PROTOCOL_VERSION:
            raise ProtocolError(protocol.INVALID_ARGUMENT, "unsupported protocol version", field="protocol")
        session.client_type = client_type
        return {
            "protocol": protocol.PROTOCOL_VERSION,
            "server_version": __version__,
            "client_type": client_type,
            **self.hello_extra(),
        }

    # -- dispatch ---------------------------------------------------------------

    async def _run_request(self, session: Session, req_id: Any, method: str, params: dict[str, Any]) -> None:
        try:
            result = await self.dispatch(session, method, params)
            reply = protocol.ok(req_id, result)
        except ProtocolError as exc:
            reply = protocol.fail(req_id, exc)
        await self._send(session, reply)

    async def dispatch(self, session: Session, method: str, params: dict[str, Any]) -> Any:
        """Run one method and return its result or raise ProtocolError."""
        if protocol.is_unsupported_namespace(method):
            raise ProtocolError(
                protocol.UNSUPPORTED_OPERATION, "voice, audio, transcription and speech are not supported in Phase 0"
            )
        builtin = _BUILTIN.get(method)
        if builtin is not None:
            return builtin(self, session, params)
        reg = self._methods.get(method)
        if reg is None:
            raise ProtocolError(protocol.UNSUPPORTED_OPERATION, f"unknown method {method}", reason="unknown_method")
        deadline = self._deadline_fn(self._commit_deadline_s) if reg.mutating else None
        ctx = RequestContext(self, session, method, deadline)
        try:
            if reg.mutating:
                return await asyncio.wait_for(reg.handler(ctx, params), self._commit_deadline_s)
            return await reg.handler(ctx, params)
        except ProtocolError:
            raise
        except TimeoutError:
            # The Store rolls back at COMMIT if the deadline passed (12.3).
            raise ProtocolError(protocol.NOT_REGISTERED, "commit not confirmed in time") from None
        except CommitDeadlineExceeded:
            raise ProtocolError(protocol.NOT_REGISTERED, "commit deadline passed; nothing was registered") from None
        except (StoreError, sqlite3.Error) as exc:
            raise ProtocolError(protocol.STORE_ERROR, f"store error: {type(exc).__name__}") from None
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.error("handler for %s failed: %s", method, type(exc).__name__)
            raise ProtocolError(protocol.INTERNAL_ERROR, f"internal error: {type(exc).__name__}") from None

    # -- output ------------------------------------------------------------------

    def _redact(self, value: Any) -> Any:
        if self._redactor is None:
            return value
        if isinstance(value, str):
            return self._redactor.redact(value)
        if isinstance(value, dict):
            return {k: self._redact(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._redact(v) for v in value]
        return value

    async def _send(self, session: Session, message: dict[str, Any]) -> bool:
        if session.closed:
            return False
        data = protocol.encode(self._redact(message))
        try:
            async with session._write_lock:
                session.writer.write(data)
                await session.writer.drain()
        except (ConnectionError, OSError):
            return False
        return True

    async def _close_session(self, session: Session) -> None:
        if session.closed:
            return
        session.closed = True
        self._sessions.pop(session.id, None)
        session.writer.close()
        with contextlib.suppress(Exception):
            await session.writer.wait_closed()


# -- built-in methods (events namespace) ------------------------------------------


def _events_subscribe(_server: RpcServer, session: Session, params: dict[str, Any]) -> dict[str, Any]:
    names = params.get("events", [])
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise ProtocolError(protocol.INVALID_ARGUMENT, "events must be a list of names", field="events")
    current = session.subscriptions
    if current is None:
        session.subscriptions = set(names)
    elif not names or not current:
        session.subscriptions = set()  # subscribing to all wins
    else:
        session.subscriptions = current | set(names)
    return {"subscribed": True}


def _events_unsubscribe(_server: RpcServer, session: Session, _params: dict[str, Any]) -> dict[str, Any]:
    session.subscriptions = None
    return {"subscribed": False}


_BUILTIN: dict[str, Callable[[RpcServer, Session, dict[str, Any]], Any]] = {
    "events.subscribe": _events_subscribe,
    "events.unsubscribe": _events_unsubscribe,
}


# -- runtime namespace and process integration -----------------------------------------


def register_runtime_methods(server: RpcServer, runtime: Runtime) -> None:
    """Register `runtime.status` (13.9: read-only, usable by the Doctor_Script)."""
    from pixie_runtime.migrate import MIGRATIONS

    supported = MIGRATIONS[-1].version if MIGRATIONS else 0

    async def status(_ctx: RequestContext, _params: dict[str, Any]) -> dict[str, Any]:
        return {
            "instance_id": runtime.instance_id,
            "ready": runtime.ready,
            "shutting_down": runtime.shutting_down,
            "version": __version__,
            "protocol": protocol.PROTOCOL_VERSION,
            "schema_version": supported,
            "supported_schema_version": supported,
        }

    server.register("runtime.status", status)
    server.hello_extra = lambda: {"instance_id": runtime.instance_id}


def attach(runtime: Runtime, **kwargs: Any) -> RpcServer:
    """Create the server for `runtime` and hook it into startup and shutdown.

    The socket is bound before READY=1 (sync startup step); accepting starts when the
    event loop runs (`serve`). Call before `runtime.start()`.
    """
    server = RpcServer(
        runtime.paths,
        runtime.clock,
        deadline_fn=lambda seconds: runtime.store.deadline_from_now(seconds) if runtime.store else 0.0,
        **kwargs,
    )
    register_runtime_methods(server, runtime)
    runtime.rpc_server = server
    runtime.add_startup_step(lambda _rt: server.bind())
    runtime.add_async_startup_step(lambda _rt: server.start())
    runtime.add_async_shutdown_step(lambda _rt: server.stop())
    runtime.add_shutdown_step(lambda _rt: server.close_socket())
    return server
