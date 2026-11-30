# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Worker, leases and result persistence (task 6.5; Requirements 2.5, 2.6, 2.9, 7.1, 7.2, 7.9, 14.1, 14.2, 2.11)."""
from __future__ import annotations
import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
import pytest
from pixie_runtime.adapter import base
from pixie_runtime.adapter.base import AdapterCapabilities, ExecutionResult
from pixie_runtime.adapter.fake import AwaitApproval, Emit, FakeAdapter
from pixie_runtime.clock import Clock
from pixie_runtime.config import load_config
from pixie_runtime.leases import GATE_AUTH_REQUIRED, GATE_FAULT, claim_next, gate_set
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.redaction import Redactor
from pixie_runtime.runtime import Runtime
from pixie_runtime.store import Store
from pixie_runtime.tasks import TaskDefaults, TaskService
from pixie_runtime.worker import Worker, attach_worker
class TestClock(Clock):
    __test__ = False
    def __init__(self) -> None:
        self.t = datetime(2026, 1, 1, tzinfo=UTC)
        self.mono = 1000.0
    def now(self) -> datetime:
        return self.t
    def monotonic(self) -> float:
        return self.mono
    def advance(self, seconds: float) -> None:
        self.t += timedelta(seconds=seconds)
        self.mono += seconds
class FailingAdapter(FakeAdapter):
    """Fake adapter whose execution ends with a chosen failure category."""
    fail_with: str | None = None
    async def get_result(self, h):  # noqa: ANN001
        result = await super().get_result(h)
        if self.fail_with is not None and result.status == "completed":
            return ExecutionResult("failed", error_category=self.fail_with)
        return result
async def _never(_s: float) -> None:
    await asyncio.Event().wait()
@pytest.fixture
def clock() -> TestClock:
    return TestClock()
@pytest.fixture
def paths(tmp_path: Path) -> RuntimePaths:
    p = RuntimePaths(tmp_path / "home")
    p.default_agent_instructions.parent.mkdir(parents=True)
    p.default_agent_instructions.write_text("I am Pixie.", encoding="utf-8")
    return p
@pytest.fixture
def store(paths: RuntimePaths, clock: TestClock):
    s = Store.open(paths, clock)
    yield s
    s.close()
@pytest.fixture
def proj(tmp_path: Path) -> Path:
    d = tmp_path / "proj"
    d.mkdir()
    return d
@pytest.fixture
def tasks(store: Store, clock: TestClock, paths: RuntimePaths, proj: Path) -> TaskService:
    return TaskService(store, clock, paths, TaskDefaults(allowed_roots=(proj,)))
def make_worker(store, clock, paths, adapter, **kw) -> Worker:
    return Worker(
        store=store, clock=clock, adapter=adapter, config=kw.pop("config", None) or load_config(paths),
        paths=paths, instance_id="inst-1", sleep=kw.pop("sleep", _never), enforce_git_check=False, **kw,
    )  # fmt: skip
def one(store: Store, sql: str, *args: Any):
    return store.run(lambda c: c.execute(sql, args).fetchone())
def rows(store: Store, sql: str, *args: Any):
    return store.run(lambda c: c.execute(sql, args).fetchall())
def new_task(tasks: TaskService, proj: Path, **kw) -> int:
    return tasks.create(request="summarise", project_dir=str(proj), profile=kw.pop("profile", "read-only"), **kw)["id"]
# ---- success path --------------------------------------------------------------------
async def test_success_claims_records_mapping_and_persists_result_first(store, clock, paths, tasks, proj):
    tid = new_task(tasks, proj)
    adapter = FakeAdapter(clock, script=[Emit("message", {"text": "hi"})], final_text="all done")
    worker = make_worker(store, clock, paths, adapter)
    assert await worker.run_next() is True
    task = one(store, "SELECT * FROM tasks WHERE id = ?", tid)
    assert task["state"] == "succeeded" and task["persistence_error"] is None
    att = one(store, "SELECT * FROM attempts WHERE task_id = ?", tid)
    assert att["instance_id"] == "inst-1" and att["outcome"] == "succeeded" and att["state"] == "finished"
    assert att["model"] is None and att["reasoning_effort"] is None  # 2.11: unset stays unset
    assert att["codex_thread_ref"] == "fake-thread-1" and att["codex_turn_ref"]
    assert one(store, "SELECT COUNT(*) FROM attempt_turns WHERE attempt_id = ?", att["id"])[0] == 1
    assert att["lease_expires_at"] - att["started_at"] == 60_000
    res = one(store, "SELECT * FROM results WHERE task_id = ?", tid)
    assert res["status"] == "succeeded" and res["summary"] == "all done"
    assert Path(res["result_path"]).read_text() == "all done"
    # Result row is committed before the terminal state event.
    ev = rows(store, "SELECT type, payload_json FROM events WHERE task_id = ? ORDER BY id", tid)
    kinds = [e["type"] for e in ev]
    assert {"attempt_started", "thread_started", "turn_started", "message", "result_persisted"} <= set(kinds)
    assert kinds.index("result_persisted") > kinds.index("message")
    assert adapter.requests[0].cwd == task["results_dir"]
    assert adapter.requests[0].sandbox.mode == "read-only"
@pytest.mark.parametrize(
    ("profile", "preauth", "expected"),
    [
        ("read-only", False, 1),
        ("workspace-write", False, 1),
        ("read-only", True, 0),
        ("workspace-write", True, 0),
    ],
)
async def test_task_and_claimed_attempt_agree_on_repeatable(store, clock, paths, tasks, proj, profile, preauth, expected):
    if preauth:
        store.run(
            lambda c: c.execute(
                "INSERT INTO preauthorizations(operation_json, operation_hash, scope_task_id, created_at)"
                " VALUES ('{}', 'h', NULL, 1)"
            )
        )
    tid = new_task(tasks, proj, profile=profile)
    assert tasks.get(tid)["repeatable"] is bool(expected)
    claimed = store.run(lambda c: claim_next(c, instance_id="inst-1", now_ms=1, lease_ms=60_000, model=None, reasoning_effort=None, backend_kind=None))
    assert claimed is not None
    att = one(store, "SELECT repeatable FROM attempts WHERE task_id = ?", tid)
    assert att["repeatable"] == expected == int(tasks.get(tid)["repeatable"])
async def test_worker_passes_isolation_thread_config(store, clock, paths, tasks, proj):
    new_task(tasks, proj)
    adapter = FakeAdapter(clock, final_text="ok")
    assert await make_worker(store, clock, paths, adapter).run_next() is True
    assert dict(adapter.requests[0].thread_config) == {"project_doc_max_bytes": 0}
async def test_model_and_effort_are_recorded_and_passed(store, clock, paths, tasks, proj):
    paths.config_file.parent.mkdir(parents=True, exist_ok=True)
    paths.config_file.write_text('[codex]\nmodel = "m-test"\nreasoning_effort = "low"\n', encoding="utf-8")
    tid = new_task(tasks, proj)
    adapter = FakeAdapter(clock)
    await make_worker(store, clock, paths, adapter, config=load_config(paths)).run_next()
    att = one(store, "SELECT model, reasoning_effort FROM attempts WHERE task_id = ?", tid)
    assert (att["model"], att["reasoning_effort"]) == ("m-test", "low")
    assert (adapter.requests[0].model, adapter.requests[0].reasoning_effort) == ("m-test", "low")
async def test_one_attempt_at_a_time_and_oldest_first(store, clock, paths, tasks, proj):
    t1, t2 = new_task(tasks, proj), new_task(tasks, proj)
    clock.advance(1)
    adapter = FakeAdapter(clock)
    worker = make_worker(store, clock, paths, adapter)
    # While an Attempt is active nothing else can be claimed (7.1).
    store.run(lambda c: claim_next(c, instance_id="x", now_ms=1, lease_ms=60_000, model=None,
                                   reasoning_effort=None, backend_kind=None))  # fmt: skip
    assert store.run(lambda c: claim_next(c, instance_id="y", now_ms=2, lease_ms=60_000, model=None,
                                          reasoning_effort=None, backend_kind=None)) is None  # fmt: skip
    assert await worker.run_next() is False
    store.run(lambda c: c.execute("UPDATE attempts SET state='finished', outcome='failed'"))
    store.run(lambda c: c.execute("UPDATE tasks SET state='cancelled' WHERE id = ?", (t1,)))
    assert await worker.run_next() is True
    assert one(store, "SELECT state FROM tasks WHERE id = ?", t2)["state"] == "succeeded"
async def test_no_claim_when_claims_not_allowed(store, clock, paths, tasks, proj):
    new_task(tasks, proj)
    worker = make_worker(store, clock, paths, FakeAdapter(clock), claims_allowed=lambda: False)
    assert await worker.run_next() is False
# ---- heartbeat -----------------------------------------------------------------------
async def test_heartbeat_extends_lease_only_while_alive(store, clock, paths, tasks, proj):
    tid = new_task(tasks, proj)
    adapter = FakeAdapter(clock, script=[AwaitApproval("a1")], alive=False)
    waiting = asyncio.Event()
    async def publish(_name: str, data: dict) -> None:
        if data["kind"] == "approval_requested":
            waiting.set()
    worker = make_worker(store, clock, paths, adapter, publish=publish)
    run = asyncio.ensure_future(worker.run_next())
    await asyncio.wait_for(waiting.wait(), 5)
    att = one(store, "SELECT * FROM attempts WHERE task_id = ?", tid)
    claimed = type("C", (), {"attempt_id": att["id"]})()
    handle = worker._handle
    clock.advance(15)
    assert await worker.heartbeat_once(claimed, handle) is False
    assert one(store, "SELECT lease_expires_at FROM attempts WHERE id = ?", att["id"])[0] == att["lease_expires_at"]
    adapter.alive = True
    assert await worker.heartbeat_once(claimed, handle) is True
    now_ms = int(clock.now().timestamp() * 1000)
    assert one(store, "SELECT lease_expires_at FROM attempts WHERE id = ?", att["id"])[0] == now_ms + 60_000
    await adapter.answer_approval(handle, "a1", "accept")
    await run
async def test_lease_write_failure_stops_attempt_and_claims(store, clock, paths, tasks, proj):
    tid = new_task(tasks, proj)
    new_task(tasks, proj)
    adapter = FakeAdapter(clock, script=[AwaitApproval("a1")], alive=True)
    calls = 0
    async def sleeper(_s: float) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:  # break the lease row, then let the heartbeat fire
            store.run(lambda c: c.execute("UPDATE attempts SET state='stale'"))
            return
        await asyncio.Event().wait()
    worker = make_worker(store, clock, paths, adapter, sleep=sleeper)
    await worker.run_next()
    assert worker.fault is True and adapter.cancel_requests  # 7.9: attempt interrupted
    assert one(store, "SELECT state FROM tasks WHERE id = ?", tid)["state"] == "running"  # left for recovery
    assert gate_set_in(store, GATE_FAULT)
    assert await worker.run_next() is False  # no new claim
def gate_set_in(store: Store, key: str) -> bool:
    return store.run(lambda c: gate_set(c, key))
# ---- mapping persistence failure (2.5, 2.6) ------------------------------------------
@pytest.mark.parametrize("fail_call", [1, 2])
async def test_refs_failure_fails_attempt(store, clock, paths, tasks, proj, fail_call):
    tid = new_task(tasks, proj)
    adapter = FakeAdapter(clock, fail_refs_on_call=fail_call)
    await make_worker(store, clock, paths, adapter).run_next()
    task = one(store, "SELECT * FROM tasks WHERE id = ?", tid)
    assert (task["state"], task["error_category"]) == ("failed", "persistence")
    att = one(store, "SELECT outcome, error_category FROM attempts WHERE task_id = ?", tid)
    assert (att["outcome"], att["error_category"]) == ("failed", "persistence")
    assert len(adapter.requests) == 1 and one(store, "SELECT COUNT(*) FROM results WHERE task_id = ?", tid)[0] == 1
# ---- preparation failures ------------------------------------------------------------
async def test_instructions_unavailable_fails_task_and_notifies(store, clock, paths, tasks, proj):
    tid = new_task(tasks, proj)
    paths.default_agent_instructions.unlink()
    told: list[tuple[str, dict]] = []
    async def notify(kind: str, data: dict) -> None:
        told.append((kind, data))
    adapter = FakeAdapter(clock)
    await make_worker(store, clock, paths, adapter, notify=notify).run_next()
    task = one(store, "SELECT * FROM tasks WHERE id = ?", tid)
    assert (task["state"], task["error_category"]) == ("failed", "instructions_unavailable")
    assert adapter.requests == []
    assert ("instructions_unavailable", {"task_id": tid, "category": "instructions_unavailable"}) in told
async def test_unenforceable_profile_blocks_without_execution(store, clock, paths, tasks, proj):
    tid = new_task(tasks, proj, profile="workspace-write")
    caps = AdapterCapabilities(sandbox_read_only=True, instruction_injection="explicit")
    adapter = FakeAdapter(clock, capabilities=caps)
    await make_worker(store, clock, paths, adapter).run_next()
    task = one(store, "SELECT * FROM tasks WHERE id = ?", tid)
    assert (task["state"], task["error_category"]) == ("blocked", "permission_unenforceable")
    assert adapter.requests == []
# ---- failure handling ----------------------------------------------------------------
async def test_authentication_blocks_and_gates_queue(store, clock, paths, tasks, proj):
    t1, t2 = new_task(tasks, proj), new_task(tasks, proj)
    adapter = FailingAdapter(clock)
    adapter.fail_with = "authentication"
    worker = make_worker(store, clock, paths, adapter)
    await worker.run_next()
    assert one(store, "SELECT * FROM tasks WHERE id = ?", t1)["error_category"] == "authentication"
    assert one(store, "SELECT state FROM tasks WHERE id = ?", t1)["state"] == "blocked"
    assert gate_set_in(store, GATE_AUTH_REQUIRED)
    assert await worker.run_next() is False
    assert one(store, "SELECT state FROM tasks WHERE id = ?", t2)["state"] == "queued"
async def test_network_retries_with_backoff_then_fails(store, clock, paths, tasks, proj):
    tid = new_task(tasks, proj, max_retries=1)
    adapter = FailingAdapter(clock)
    adapter.fail_with = "network"
    worker = make_worker(store, clock, paths, adapter)
    await worker.run_next()
    task = one(store, "SELECT * FROM tasks WHERE id = ?", tid)
    assert (task["state"], task["retries_used"]) == ("queued", 1)
    assert await worker.run_next() is False  # backoff of 2 s not elapsed
    clock.advance(2)
    assert await worker.run_next() is True
    task = one(store, "SELECT * FROM tasks WHERE id = ?", tid)
    assert (task["state"], task["error_category"]) == ("failed", "network")
    assert one(store, "SELECT status FROM results WHERE task_id = ?", tid)["status"] == "failed"
    assert one(store, "SELECT COUNT(*) FROM approvals")[0] == 0
async def test_network_after_recorded_external_action_blocks_with_retry_review(store, clock, paths, tasks, proj):
    tid = new_task(tasks, proj, max_retries=3)
    store.run(lambda c: c.execute(
        "INSERT INTO events(ts, task_id, type, payload_json) VALUES (1, ?, 'external_action_begin',"
        " '{\"operation_hash\":\"h1\",\"source\":\"runtime_tool\"}')", (tid,)))  # fmt: skip
    adapter = FailingAdapter(clock)
    adapter.fail_with = "network"
    await make_worker(store, clock, paths, adapter).run_next()
    task = one(store, "SELECT * FROM tasks WHERE id = ?", tid)
    assert (task["state"], task["error_category"], task["retries_used"]) == ("blocked", "possible_external_action", 0)
    appr = rows(store, "SELECT kind, status, operation_json FROM approvals WHERE task_id = ?", tid)
    assert [(a["kind"], a["status"]) for a in appr] == [("retry_review", "pending")]
    assert "h1" in appr[0]["operation_json"]
    assert one(store, "SELECT COUNT(*) FROM attempts WHERE task_id = ?", tid)[0] == 1  # no replacement
# ---- result persistence failure (14.2) -------------------------------------------------
async def test_result_failure_records_persistence_error_and_keeps_state(store, clock, paths, tasks, proj, monkeypatch):
    tid = new_task(tasks, proj)
    def boom(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr("pixie_runtime.worker.write_result_file", boom)
    await make_worker(store, clock, paths, FakeAdapter(clock)).run_next()
    task = one(store, "SELECT * FROM tasks WHERE id = ?", tid)
    assert task["state"] == "succeeded" and task["persistence_error"]
    assert one(store, "SELECT COUNT(*) FROM results WHERE task_id = ?", tid)[0] == 0
# ---- redaction (15.2) ------------------------------------------------------------------
async def test_events_and_result_are_redacted(store, clock, paths, tasks, proj):
    tid = new_task(tasks, proj)
    secret = "SYN~s3cretvalue"
    adapter = FakeAdapter(clock, script=[Emit("message", {"text": f"key {secret}"})], final_text=f"out {secret}")
    await make_worker(store, clock, paths, adapter, redactor=Redactor([("API_KEY", secret)])).run_next()
    dump = json.dumps([tuple(r) for r in rows(store, "SELECT payload_json FROM events WHERE task_id = ?", tid)])
    dump += json.dumps([tuple(r) for r in rows(store, "SELECT summary, result_path FROM results")])
    assert secret not in dump
    res = one(store, "SELECT result_path FROM results WHERE task_id = ?", tid)
    assert secret not in Path(res["result_path"]).read_text()
# ---- Runtime hooks ---------------------------------------------------------------------
async def test_attach_worker_hooks_and_sigterm_gate(paths, clock, proj):
    rt = Runtime(paths, clock, notifier=lambda: None)
    adapter = FakeAdapter(clock)
    holder = attach_worker(rt, adapter, sleep=_never, enforce_git_check=False)
    rt.start()
    try:
        for step in rt._async_startup_steps:
            await step(rt)
        worker = holder["worker"]
        assert adapter.started and worker.can_claim()
        rt.request_shutdown()  # SIGTERM path: claims_allowed turns false
        assert not rt.claims_allowed and not worker.can_claim()
        for step in reversed(rt._async_shutdown_steps):
            await step(rt)
        assert adapter.closed
    finally:
        rt.shutdown()
