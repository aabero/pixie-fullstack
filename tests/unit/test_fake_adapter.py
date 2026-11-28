# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Fake adapter example tests (task 5.3; requirements 19.8, 2.5, 2.6)."""
from __future__ import annotations

import asyncio

import pytest

from pixie_runtime.adapter import base
from pixie_runtime.adapter.base import (
    AdapterCapabilities,
    BackendRef,
    BackendRefs,
    CodexAdapter,
    ExecutionRequest,
    RefsPersistenceError,
    SandboxSpec,
)
from pixie_runtime.adapter.fake import AwaitApproval, Emit, FakeAdapter
from pixie_runtime.clock import Clock


class StepClock(Clock):
    def __init__(self) -> None:
        self.t = 0.0

    def now(self):  # pragma: no cover - unused
        raise NotImplementedError

    def monotonic(self) -> float:
        self.t += 1.0
        return self.t


def _req() -> ExecutionRequest:
    return ExecutionRequest("inst", "prompt", "/tmp/x", SandboxSpec("read-only", "/tmp/x"))


async def _collect(adapter, handle):
    return [e async for e in adapter.observe(handle)]


async def _noop(refs: BackendRefs) -> None:
    return None


async def _settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


def test_fake_satisfies_protocol() -> None:
    assert isinstance(FakeAdapter(StepClock()), CodexAdapter)


async def test_scripted_events_in_order() -> None:
    a = FakeAdapter(StepClock(), script=[Emit(base.MESSAGE, {"text": "a"}), Emit(base.PROGRESS, {"n": 1})])
    h = await a.submit(_req(), _noop)
    events = await _collect(a, h)
    assert [e.kind for e in events] == [
        base.THREAD_STARTED, base.TURN_STARTED, base.MESSAGE, base.PROGRESS, base.RESULT,
    ]
    assert [e.seq for e in events] == list(range(5))
    assert all(e.received_at is not None for e in events)
    assert (await a.get_result(h)).status == "completed"
    assert [r.turn_ref is None for r in a.refs_reported] == [True, False]


async def test_blocked_approval_waits_until_answered() -> None:
    a = FakeAdapter(StepClock(), script=[AwaitApproval("ap1"), Emit(base.MESSAGE, {"text": "after"})])
    h = await a.submit(_req(), _noop)
    await _settle()
    run = a._runs[h.attempt_id]
    assert not run.done.is_set()
    assert base.APPROVAL_REQUESTED in [run.queue.get_nowait().kind for _ in range(run.queue.qsize())]
    await a.answer_approval(h, "ap1", "decline")
    result = await a.get_result(h)
    assert result.status == "completed"
    assert a.decisions == {"ap1": "decline"}


async def test_cancel_honoured_interrupts_blocked_approval() -> None:
    a = FakeAdapter(StepClock(), script=[AwaitApproval("ap1")])
    h = await a.submit(_req(), _noop)
    await _settle()
    await a.request_cancel(h)
    assert (await a.get_result(h)).status == "interrupted"


async def test_ignored_cancellation_keeps_running() -> None:
    a = FakeAdapter(StepClock(), script=[AwaitApproval("ap1")], ignore_cancel=True)
    h = await a.submit(_req(), _noop)
    await _settle()
    await a.request_cancel(h)
    await _settle()
    assert a.cancel_requests == [h.attempt_id]
    assert not a._runs[h.attempt_id].done.is_set()
    await a.answer_approval(h, "ap1", "accept")
    assert (await a.get_result(h)).status == "completed"


async def test_liveness_configurable_and_force_stop() -> None:
    a = FakeAdapter(StepClock(), liveness="unknown", alive=True)
    h = await a.submit(_req(), _noop)
    assert await a.is_alive(h) is True
    ref = BackendRef(thread_ref="t")
    assert await a.confirm_inactive(ref) == "unknown"
    a.liveness = "active"
    assert await a.confirm_inactive(ref) == "active"
    await a.force_stop(ref)
    assert await a.confirm_inactive(ref) == "inactive"
    assert await a.is_alive(h) is False


def test_capability_flags_settable() -> None:
    assert FakeAdapter(StepClock(), capabilities=AdapterCapabilities()).capabilities.interrupt is False
    caps = AdapterCapabilities(interrupt=True, instruction_injection="inline")
    a = FakeAdapter(StepClock(), capabilities=caps)
    assert a.capabilities.interrupt is True
    a.capabilities = AdapterCapabilities.from_mapping({"read_confinement": True})
    assert a.capabilities.read_confinement is True and a.capabilities.interrupt is False


async def test_on_refs_failure_on_thread_ref_ends_attempt() -> None:
    a = FakeAdapter(StepClock(), fail_refs_on_call=1)
    with pytest.raises(RefsPersistenceError):
        await a.submit(_req(), _noop)
    assert a._runs == {}


async def test_on_refs_failure_on_turn_ref_fails_attempt() -> None:
    a = FakeAdapter(StepClock(), script=[Emit(base.MESSAGE, {"text": "x"})], fail_refs_on_call=2)
    h = await a.submit(_req(), _noop)
    events = await _collect(a, h)
    assert [e.kind for e in events] == [base.ERROR]
    result = await a.get_result(h)
    assert (result.status, result.error_category) == ("failed", "refs_persistence")
