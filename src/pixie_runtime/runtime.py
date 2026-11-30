# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Runtime process startup and shutdown (Requirements 7.10, 9.2, 9.3, 9.5, 4.2).

Startup order (design: restart sequence): single-instance lock (exit 75), configuration
(exit 78 on error), Store schema check (exit 78 on pending migration or newer schema),
new `instance_id`, then `READY=1`. Later tasks register their steps (reconciliation 10.x,
RPC server 6.2, Worker and Scheduler) through `add_startup_step` / `add_shutdown_step`;
those run before readiness and at shutdown respectively. SIGTERM and SIGINT set
`shutting_down` so no further claims happen. Recording the interruption of a live Attempt
is completed in task 10.5 as a shutdown step.
"""

from __future__ import annotations

import asyncio
import fcntl
import os
import signal
import sys
import uuid
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from pixie_runtime import sdnotify
from pixie_runtime.clock import Clock, SystemClock
from pixie_runtime.config import Config, ConfigError, load_config
from pixie_runtime.migrate import EXIT_REFUSED, SchemaError
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.store import Store

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_ALREADY_RUNNING = 75  # sysexits EX_TEMPFAIL: a second instance is refused
EXIT_CONFIG = EXIT_REFUSED  # 78 sysexits EX_CONFIG: bad configuration or Store schema

Step = Callable[["Runtime"], None]
AsyncStep = Callable[["Runtime"], Awaitable[object]]


class AlreadyRunning(Exception):
    exit_code = EXIT_ALREADY_RUNNING

    def __init__(self, lock_file: Path) -> None:
        self.lock_file = lock_file
        super().__init__(f"another Pixie Runtime instance holds the lock {lock_file}")


class InstanceLock:
    """Exclusive non-blocking `flock` on `run/runtime.lock`, held for the process lifetime."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._fd: int | None = None

    def acquire(self) -> None:
        if self._fd is not None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self._path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise AlreadyRunning(self._path) from None
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
        finally:
            os.close(self._fd)
            self._fd = None

    @property
    def held(self) -> bool:
        return self._fd is not None


class Runtime:
    def __init__(
        self,
        paths: RuntimePaths,
        clock: Clock | None = None,
        notifier: Callable[[], object] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.paths = paths
        self.clock = clock or SystemClock()
        self._env = env
        self._notify_ready = notifier or (lambda: sdnotify.notify_ready(self._env))
        self._lock = InstanceLock(paths.lock_file)
        self._startup_steps: list[Step] = []
        self._shutdown_steps: list[Step] = []
        self._async_startup_steps: list[AsyncStep] = []
        self._async_shutdown_steps: list[AsyncStep] = []
        self._async_startup_steps: list[AsyncStep] = []
        self._async_shutdown_steps: list[AsyncStep] = []
        self._stop_event: asyncio.Event | None = None
        self.config: Config | None = None
        self.store: Store | None = None
        self.instance_id: str | None = None
        self.rpc_server: Any = None  # set by `server.attach`; services register methods on it
        self.shutting_down = False
        self.ready = False

    # -- registration for later tasks ------------------------------------------

    def add_startup_step(self, step: Step) -> None:
        self._startup_steps.append(step)

    def add_shutdown_step(self, step: Step) -> None:
        self._shutdown_steps.append(step)

    def add_async_startup_step(self, step: AsyncStep) -> None:
        """A step run inside `serve` once the event loop exists (for example the RPC server)."""
        self._async_startup_steps.append(step)

    def add_async_shutdown_step(self, step: AsyncStep) -> None:
        """A step awaited at the end of `serve`, in reverse registration order."""
        self._async_shutdown_steps.append(step)

    # -- claims -----------------------------------------------------------------

    @property
    def claims_allowed(self) -> bool:
        """The Worker and Scheduler may claim or enqueue only while this is true."""
        return self.ready and not self.shutting_down

    # -- lifecycle --------------------------------------------------------------

    def start(self) -> None:
        """Run the startup sequence. Raises AlreadyRunning, ConfigError or SchemaError.

        On any failure everything acquired so far is released.
        """
        try:
            self._lock.acquire()
            self.config = load_config(self.paths)
            self.store = Store.open(self.paths, self.clock)
            self.instance_id = str(uuid.uuid4())
            for step in self._startup_steps:
                step(self)
            self.ready = True
            self._notify_ready()
        except BaseException:
            self._teardown()
            raise

    def request_shutdown(self) -> None:
        """Stop claims. Safe to call from a signal handler context on the loop thread."""
        self.shutting_down = True
        if self._stop_event is not None:
            self._stop_event.set()

    def shutdown(self) -> None:
        """Stop claims, run shutdown steps, close the Store and release the lock."""
        self.shutting_down = True
        self._teardown()

    def _teardown(self) -> None:
        try:
            if self.ready:
                for step in self._shutdown_steps:
                    try:
                        step(self)
                    except Exception as exc:  # keep closing; report the type only
                        print(f"pixie-runtime: shutdown step failed: {type(exc).__name__}", file=sys.stderr)
        finally:
            self.ready = False
            try:
                if self.store is not None:
                    self.store.close()
                    self.store = None
            finally:
                self._lock.release()

    async def serve(self) -> None:
        """Wait for SIGTERM or SIGINT (or `request_shutdown`) after a successful `start`."""
        loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        if self.shutting_down:
            self._stop_event.set()
        installed: list[signal.Signals] = []
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.request_shutdown)
            installed.append(sig)
        try:
            for astep in self._async_startup_steps:
                await astep(self)
            await self._stop_event.wait()
        finally:
            for sig in installed:
                loop.remove_signal_handler(sig)
            for astep in reversed(self._async_shutdown_steps):
                try:
                    await astep(self)
                except Exception as exc:
                    print(f"pixie-runtime: shutdown step failed: {type(exc).__name__}", file=sys.stderr)


def attach_adapter(runtime: Runtime, adapter: Any, **worker_kwargs: Any) -> dict[str, Any]:
    """Wire one adapter into the Runtime: the conversation lane and the Worker (tasks 6.6, 6.5).

    Call before `runtime.start()`. Production passes no adapter until task 8.1 provides the real one;
    tests inject the fake adapter. Returns the holder that gets the Worker under `"worker"`."""
    from pixie_runtime.conversations import attach_conversations
    from pixie_runtime.worker import attach_worker

    attach_conversations(runtime, adapter)
    return attach_worker(runtime, adapter, **worker_kwargs)


def run_runtime(
    paths: RuntimePaths | None = None,
    clock: Clock | None = None,
    env: Mapping[str, str] | None = None,
    adapter_factory: Callable[[Clock], Any] | None = None,
) -> int:
    """Process entry point. Returns the exit code: 0, 1, 75 or 78.

    `adapter_factory` is called with the Runtime's Clock and returns an adapter; the default (None)
    attaches no adapter and no Worker, which stays the production behavior until task 8.1."""
    paths = paths or RuntimePaths.resolve(env)
    runtime = Runtime(paths, clock, env=env)
    from pixie_runtime.server import attach  # local import: server imports Runtime types only

    attach(runtime)
    from pixie_runtime.rpc_tasks import attach_task_methods

    attach_task_methods(runtime)
    if adapter_factory is None:
        from pixie_runtime.conversations import attach_conversations

        attach_conversations(runtime)
    else:
        attach_adapter(runtime, adapter_factory(runtime.clock))
    try:
        runtime.start()
    except AlreadyRunning as exc:
        print(f"pixie-runtime: {exc}", file=sys.stderr)
        return EXIT_ALREADY_RUNNING
    except (ConfigError, SchemaError) as exc:
        print(f"pixie-runtime: {exc}", file=sys.stderr)
        return getattr(exc, "exit_code", EXIT_CONFIG) if isinstance(exc, SchemaError) else EXIT_CONFIG
    except Exception as exc:
        print(f"pixie-runtime: startup failed: {type(exc).__name__}", file=sys.stderr)
        return EXIT_ERROR
    try:
        asyncio.run(runtime.serve())
    finally:
        runtime.shutdown()
    return EXIT_OK


def main() -> int:
    return run_runtime()


if __name__ == "__main__":
    raise SystemExit(main())
