# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Scripted adapter for automated tests (requirement 19.8; see also 2.5 and 2.6).

It emits chosen events in order, can block on approvals, can ignore cancellation, reports any
`Liveness`, takes any capability flags, and can fail `on_refs`. It never sleeps: ordering comes
from the script and the injected Clock only.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pixie_runtime.adapter import base
from pixie_runtime.adapter.base import (
    ApplicationEvent,
    AuthStatus,
    BackendRef,
    BackendRefs,
    Decision,
    ExecutionHandle,
    ExecutionRequest,
    ExecutionResult,
    Liveness,
    ModelCatalog,
    OnRefs,
    RefsPersistenceError,
    RefsReporter,
)
from pixie_runtime.clock import Clock


@dataclass(frozen=True, slots=True)
class Emit:
    """Emit one Application_Event."""

    kind: str
    payload: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AwaitApproval:
    """Emit `approval_requested`, then block until `answer_approval` (or an honoured cancel)."""

    approval_ref: str
    payload: Mapping[str, Any] = field(default_factory=dict)


ScriptStep = Emit | AwaitApproval


class _Run:
    def __init__(self, handle: ExecutionHandle, reporter: RefsReporter, script: Sequence[ScriptStep]) -> None:
        self.handle = handle
        self.reporter = reporter
        self.script = tuple(script)
        self.queue: asyncio.Queue[ApplicationEvent | None] = asyncio.Queue()
        self.seq = 0
        self.cancel = asyncio.Event()
        self.approvals: dict[str, asyncio.Future[Decision]] = {}
        self.result: ExecutionResult | None = None
        self.done = asyncio.Event()
        self.task: asyncio.Task[None] | None = None


class FakeAdapter:
    def __init__(
        self,
        clock: Clock,
        *,
        capabilities: base.AdapterCapabilities | None = None,
        script: Sequence[ScriptStep] = (),
        final_text: str | None = "done",
        ignore_cancel: bool = False,
        liveness: Liveness = "inactive",
        alive: bool = False,
        auth_status: AuthStatus = "ok",
        models: ModelCatalog | None = None,
        fail_refs_on_call: int | None = None,
    ) -> None:
        self._clock = clock
        self.capabilities = capabilities if capabilities is not None else base.SPIKE_CAPABILITIES
        self.script: tuple[ScriptStep, ...] = tuple(script)
        self.final_text = final_text
        self.ignore_cancel = ignore_cancel
        self.liveness: Liveness = liveness
        self.alive = alive
        self.auth_status: AuthStatus = auth_status
        self.models = models
        # 1-based index of the `on_refs` call that is made to fail (1 = thread ref, 2 = turn ref).
        self.fail_refs_on_call = fail_refs_on_call
        self.started = False
        self.closed = False
        self.requests: list[ExecutionRequest] = []
        self.refs_reported: list[BackendRefs] = []
        self.decisions: dict[str, Decision] = {}
        self.cancel_requests: list[str] = []
        self.force_stopped: list[BackendRef] = []
        self._runs: dict[str, _Run] = {}
        self._count = 0

    # ---- lifecycle and probes ------------------------------------------------------
    async def start(self) -> None:
        self.started = True

    async def close(self) -> None:
        self.closed = True
        for run in self._runs.values():
            if run.task is not None and not run.task.done():
                run.task.cancel()

    async def check_auth(self) -> AuthStatus:
        return self.auth_status

    async def list_models(self) -> ModelCatalog | None:
        return self.models

    # ---- execution -----------------------------------------------------------------
    async def submit(self, req: ExecutionRequest, on_refs: OnRefs) -> ExecutionHandle:
        self._count += 1
        n = self._count
        attempt_id = f"fake-attempt-{n}"
        refs = BackendRefs(thread_ref=req.resume_thread_ref or f"fake-thread-{n}")
        handle = ExecutionHandle(attempt_id, refs)
        self.requests.append(req)
        calls = 0

        async def counted(r: BackendRefs) -> None:
            nonlocal calls
            calls += 1
            if self.fail_refs_on_call == calls:
                raise OSError("injected on_refs failure")
            self.refs_reported.append(r)
            await on_refs(r)

        reporter = RefsReporter(counted)
        reporter.ensure_open()
        await reporter.report(refs)  # raises RefsPersistenceError: nothing is submitted
        run = _Run(handle, reporter, self.script)
        self._runs[attempt_id] = run
        run.task = asyncio.get_running_loop().create_task(self._drive(run))
        return handle

    def observe(self, h: ExecutionHandle) -> AsyncIterator[ApplicationEvent]:
        run = self._runs[h.attempt_id]

        async def gen() -> AsyncIterator[ApplicationEvent]:
            while True:
                item = await run.queue.get()
                if item is None:
                    return
                yield item

        return gen()

    async def answer_approval(self, h: ExecutionHandle, approval_ref: str, decision: Decision) -> None:
        run = self._runs[h.attempt_id]
        self.decisions[approval_ref] = decision
        fut = run.approvals.get(approval_ref)
        if fut is None:
            fut = asyncio.get_running_loop().create_future()
            run.approvals[approval_ref] = fut
        if not fut.done():
            fut.set_result(decision)

    async def request_cancel(self, h: ExecutionHandle) -> None:
        self.cancel_requests.append(h.attempt_id)
        if not self.ignore_cancel:
            self._runs[h.attempt_id].cancel.set()

    async def get_result(self, h: ExecutionHandle) -> ExecutionResult:
        run = self._runs[h.attempt_id]
        await run.done.wait()
        assert run.result is not None
        return run.result

    # ---- liveness ------------------------------------------------------------------
    async def is_alive(self, h: ExecutionHandle) -> bool:
        return self.alive

    async def confirm_inactive(self, ref: BackendRef) -> Liveness:
        return self.liveness

    async def force_stop(self, ref: BackendRef) -> None:
        self.force_stopped.append(ref)
        self.liveness = "inactive"
        self.alive = False

    # ---- driver --------------------------------------------------------------------
    def _emit(self, run: _Run, kind: str, payload: Mapping[str, Any]) -> None:
        run.queue.put_nowait(ApplicationEvent(kind, dict(payload), run.seq, self._clock.monotonic()))
        run.seq += 1

    def _finish(self, run: _Run, result: ExecutionResult) -> None:
        run.result = result
        run.queue.put_nowait(None)
        run.done.set()

    async def _wait_approval(self, run: _Run, ref: str) -> bool:
        """Return True if answered, False if an honoured cancel interrupted the wait."""
        fut = run.approvals.get(ref)
        if fut is None:
            fut = asyncio.get_running_loop().create_future()
            run.approvals[ref] = fut
        cancel = asyncio.ensure_future(run.cancel.wait())
        try:
            await asyncio.wait({fut, cancel}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            cancel.cancel()
        return fut.done()

    async def _drive(self, run: _Run) -> None:
        try:
            await run.reporter.report(BackendRefs(run.handle.refs.thread_ref, f"fake-turn-{run.handle.attempt_id}"))
        except RefsPersistenceError:
            self._emit(run, base.ERROR, {"category": "refs_persistence"})
            self._finish(run, ExecutionResult("failed", error_category="refs_persistence"))
            return
        self._emit(run, base.THREAD_STARTED, {"thread_ref": run.handle.refs.thread_ref})
        self._emit(run, base.TURN_STARTED, {})
        for step in run.script:
            if run.cancel.is_set():
                break
            if isinstance(step, Emit):
                self._emit(run, step.kind, step.payload)
                await asyncio.sleep(0)  # yield to the loop only; no timing
            else:
                self._emit(run, base.APPROVAL_REQUESTED, {**step.payload, "approval_ref": step.approval_ref})
                if not await self._wait_approval(run, step.approval_ref):
                    break
        if run.cancel.is_set():
            self._emit(run, base.CANCEL_ACKNOWLEDGED, {})
            self._finish(run, ExecutionResult("interrupted"))
            return
        self._emit(run, base.RESULT, {"text": self.final_text})
        self._finish(run, ExecutionResult("completed", final_text=self.final_text))
