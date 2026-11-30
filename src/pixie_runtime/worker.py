# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""The Worker: one Attempt at a time, with leases and Result persistence (task 6.5).
Requirements 2.5, 2.6, 2.9, 7.1, 7.2, 7.9, 14.1, 14.2, 2.11. Design: "Worker, leases, timeout".
Flow: claim (one transaction) -> prepare prompt and sandbox -> `adapter.submit` with a write-ahead
`on_refs` -> consume events (redacted, persisted, published) while a heartbeat extends the lease only
while the adapter reports the execution alive -> persist the Result, then make the terminal
transition in a separate transaction (a Result failure records `persistence_error` and does not
change the State the finish produces).
Not in this task: the Approval Service, timeout accounting, cancellation, the watchdog and
recovery. A graceful stop leaves the live Attempt for recovery (10.x).
"""
from __future__ import annotations
import asyncio
import contextlib
import json
import sqlite3
import sys
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from pixie_runtime.adapter.base import (
    ApplicationEvent,
    AttemptEnded,
    BackendRefs,
    CodexAdapter,
    ExecutionHandle,
    ExecutionRequest,
    ExecutionResult,
    RefsPersistenceError,
    SandboxSpec,
)
from pixie_runtime.clock import Clock
from pixie_runtime.config import Config
from pixie_runtime.leases import (
    GATE_AUTH_REQUIRED,
    GATE_FAULT,
    REVIEW_REQUIRED,
    ClaimedAttempt,
    claim_next,
    create_retry_review,
    end_attempt,
    extend_lease,
    insert_event,
    mark_attempt_running,
    record_refs,
    retry_safety,
    set_gate,
)
from pixie_runtime.lifecycle import BLOCKED, FAILED, QUEUED, SUCCEEDED
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.prompts import (
    ConversationExcerpt,
    InstructionsUnavailable,
    PromptParts,
    UnsafeWorkingDirectory,
    prepare_execution,
)
from pixie_runtime.redaction import LeakBlocked, Redactor
from pixie_runtime.repo import apply_transition, epoch_ms, record_credential_leak_blocked
from pixie_runtime.results import insert_result, write_result_file
from pixie_runtime.store import Store, StoreError
SUMMARY_LIMIT = 500
POLL_SECONDS = 1.0
EVENT_NAME = "task.event"
# Error categories (design, "Application types").
AUTHENTICATION = "authentication"
USAGE_LIMIT = "usage_limit"
NETWORK = "network"
BACKEND_ERROR = "backend_error"
PERSISTENCE = "persistence"
INTERRUPTED = "interrupted"
POSSIBLE_EXTERNAL_ACTION = "possible_external_action"
PERMISSION_UNENFORCEABLE = "permission_unenforceable"
CONFIGURATION = "configuration"
POLICY_VIOLATION = "policy_violation"
_KNOWN_CATEGORIES = frozenset({AUTHENTICATION, USAGE_LIMIT, NETWORK})
# Streamed text is published but not stored: the final text is stored as the Result.
_NOT_PERSISTED = frozenset({"message_delta"})
Sleeper = Callable[[float], Awaitable[None]]
Publisher = Callable[[str, dict[str, Any]], Awaitable[object]]
Notifier = Callable[[str, dict[str, Any]], Awaitable[object]]
class PermissionUnenforceable(Exception):
    """The backend cannot enforce the Task's Permission_Profile (8.13): no execution starts."""
def plan_sandbox(task: Mapping[str, Any], config: Config, capabilities: Any) -> SandboxSpec:
    """Profile to SandboxSpec per the design table; fails closed on a missing capability.
    Stand-in until `permissions.py` exists; the Worker takes any callable with this signature."""
    profile = task["profile"]
    results_dir = str(task["results_dir"])
    if profile == "read-only":
        if not capabilities.sandbox_read_only:
            raise PermissionUnenforceable("backend cannot enforce read-only")
        writable: tuple[str, ...] = ()
        mode = "read-only"
    elif profile == "workspace-write":
        if not capabilities.sandbox_writable_roots:
            raise PermissionUnenforceable("backend cannot limit writes to listed roots")
        writable = (results_dir,)
        mode = "workspace-write"
    else:
        raise PermissionUnenforceable(f"unknown profile {profile!r}")
    reads: tuple[str, ...] = ()
    if capabilities.read_confinement:
        vault = config.vault_path
        reads = tuple(str(p) for p in (task["project_dir"], vault, results_dir) if p)
    return SandboxSpec(
        mode=mode,
        cwd=results_dir,
        writable_roots=writable,
        read_roots=reads,
        network=False,
        approval_policy="on-request" if capabilities.approval_requests else "never",
    )
Planner = Callable[[Mapping[str, Any], Config, Any], SandboxSpec]
@dataclass(slots=True)
class _Outcome:
    state: str  # succeeded | failed | blocked | queued | none (left for recovery)
    attempt_outcome: str
    category: str | None = None
    message: str | None = None
    text: str | None = None
class Worker:
    def __init__(
        self,
        *,
        store: Store,
        clock: Clock,
        adapter: CodexAdapter,
        config: Config,
        paths: RuntimePaths,
        instance_id: str,
        redactor: Redactor | None = None,
        claims_allowed: Callable[[], bool] = lambda: True,
        sleep: Sleeper = asyncio.sleep,
        publish: Publisher | None = None,
        notify: Notifier | None = None,
        planner: Planner = plan_sandbox,
        preferences: Callable[[], str | None] | None = None,
        enforce_git_check: bool = True,
    ) -> None:
        self._store = store
        self._clock = clock
        self._adapter = adapter
        self._config = config
        self._paths = paths
        self._instance_id = instance_id
        self._redactor = redactor or Redactor()
        self._claims_allowed = claims_allowed
        self._sleep = sleep
        self._publish = publish
        self._notify = notify
        self._planner = planner
        self._preferences = preferences
        self._enforce_git_check = enforce_git_check
        w = config.get
        self._lease_ms = int(w("worker", "lease_seconds")) * 1000
        self._heartbeat_s = float(w("worker", "heartbeat_seconds"))
        self._backoff_min = float(w("worker", "backoff_min_seconds"))
        self._backoff_max = float(w("worker", "backoff_max_seconds"))
        self._not_before: dict[int, float] = {}  # Task id -> Clock.monotonic() earliest re-claim
        self._wake = asyncio.Event()
        self._stopping = False
        self._fault = False
        self._handle: ExecutionHandle | None = None
        self._loop_task: asyncio.Task[None] | None = None
    # ---- state -----------------------------------------------------------------------
    @property
    def fault(self) -> bool:
        return self._fault
    @property
    def busy(self) -> bool:
        return self._handle is not None
    def can_claim(self) -> bool:
        return self._claims_allowed() and not self._stopping and not self._fault
    def wake(self) -> None:
        """Tell the idle loop that a Task may be claimable."""
        self._wake.set()
    # ---- loop ------------------------------------------------------------------------
    async def run_next(self) -> bool:
        """Claim and fully execute one Task. False when nothing was claimed."""
        if not self.can_claim():
            return False
        now_ms = epoch_ms(self._clock)
        mono = self._clock.monotonic()
        skip = [t for t, nb in self._not_before.items() if nb > mono]
        cfg = self._config
        claimed = await self._store.run_async(
            lambda conn: claim_next(
                conn,
                instance_id=self._instance_id,
                now_ms=now_ms,
                lease_ms=self._lease_ms,
                model=cfg.model,
                reasoning_effort=cfg.reasoning_effort,
                backend_kind=cfg.codex_interface,
                skip_task_ids=skip,
            )
        )
        if claimed is None:
            return False
        self._not_before.pop(int(claimed.task["id"]), None)
        await self._execute(claimed)
        return True
    async def run_forever(self) -> None:
        while self.can_claim():
            try:
                did = await self.run_next()
            except StoreError as exc:
                await self._enter_fault(exc)
                return
            if not did:
                await self._idle()
    async def _idle(self) -> None:
        self._wake.clear()
        waiter = asyncio.ensure_future(self._wake.wait())
        timer = asyncio.ensure_future(self._sleep(POLL_SECONDS))
        try:
            await asyncio.wait({waiter, timer}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for f in (waiter, timer):
                f.cancel()
            await asyncio.gather(waiter, timer, return_exceptions=True)
    def start(self) -> None:
        if self._loop_task is None:
            self._loop_task = asyncio.get_running_loop().create_task(self.run_forever())
    async def stop(self) -> None:
        """Stop claiming. A live Attempt gets a cancel request and is left for recovery (10.5)."""
        self._stopping = True
        self.wake()
        handle = self._handle
        if handle is not None:
            with contextlib.suppress(Exception):
                await self._adapter.request_cancel(handle)
        task = self._loop_task
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self._loop_task = None
    # ---- execution -------------------------------------------------------------------
    async def _execute(self, claimed: ClaimedAttempt) -> None:
        task = claimed.task
        task_id, attempt_id = int(task["id"]), claimed.attempt_id
        try:
            request = await self._prepare(claimed)
        except PermissionUnenforceable as exc:
            return await self._conclude(claimed, _Outcome(BLOCKED, "failed", PERMISSION_UNENFORCEABLE, str(exc)))
        except InstructionsUnavailable as exc:
            outcome = _Outcome(FAILED, "failed", exc.category, f"Agent_Instructions unavailable: {exc.reason}")
            await self._conclude(claimed, outcome)
            await self._tell("instructions_unavailable", {"task_id": task_id, "category": exc.category})
            return
        except LeakBlocked as exc:
            await self._record_leak(exc, task_id, attempt_id)
            return await self._conclude(
                claimed, _Outcome(FAILED, "failed", POLICY_VIOLATION, "a credential was found in the prompt; blocked")
            )
        except (UnsafeWorkingDirectory, OSError) as exc:
            return await self._conclude(claimed, _Outcome(FAILED, "failed", CONFIGURATION, type(exc).__name__))
        async def on_refs(refs: BackendRefs) -> None:
            now = epoch_ms(self._clock)
            await self._store.run_async(lambda conn: record_refs(conn, attempt_id, refs, now))
        try:
            handle = await self._adapter.submit(request, on_refs)
        except (RefsPersistenceError, AttemptEnded):
            return await self._conclude(
                claimed, _Outcome(FAILED, "failed", PERSISTENCE, "persisting the backend reference mapping failed")
            )
        except Exception as exc:  # noqa: BLE001 - adapter failure, reported by type only
            return await self._conclude(claimed, self._classify_exception(exc))
        self._handle = handle
        try:
            await self._store.run_async(lambda conn: mark_attempt_running(conn, attempt_id))
            outcome = await self._observe(claimed, handle)
        except StoreError as exc:
            await self._enter_fault(exc)
            return
        finally:
            self._handle = None
        if outcome is not None:
            await self._conclude(claimed, outcome)
    async def _prepare(self, claimed: ClaimedAttempt) -> ExecutionRequest:
        task = claimed.task
        caps = self._adapter.capabilities
        sandbox = self._planner(task, self._config, caps)
        excerpts: list[ConversationExcerpt] = []
        if task.get("context_json"):
            with contextlib.suppress(ValueError, TypeError, KeyError):
                for item in json.loads(task["context_json"]).get("excerpts", []):
                    excerpts.append(ConversationExcerpt(str(item["role"]), str(item["text"])))
        vault = self._config.vault_path
        parts = PromptParts(
            request=task["request"],
            project_directory=task["project_dir"],
            results_location=task["results_dir"],
            profile=task["profile"],
            excerpts=excerpts,
            preferences=self._preferences() if self._preferences else None,
            vault_path=str(vault) if vault else None,
        )
        prepared = prepare_execution(
            capabilities=caps,
            instructions_path=self._config.agent_instructions_path,
            parts=parts,
            workdir=Path(task["results_dir"]),
            runtime_home=self._paths.home,
            redactor=self._redactor,
            codex_home=self._config.codex_home,
            enforce_git_check=self._enforce_git_check,
        )
        return ExecutionRequest(
            instructions=prepared.instructions,
            prompt=prepared.prompt,
            cwd=prepared.cwd,
            sandbox=sandbox,
            model=self._config.model,
            reasoning_effort=self._config.reasoning_effort,
            thread_config=prepared.thread_config,
        )
    @staticmethod
    def _classify_exception(exc: Exception) -> _Outcome:
        category = getattr(exc, "category", None) or getattr(exc, "error_category", None)
        if category == AUTHENTICATION:
            return _Outcome(BLOCKED, "failed", AUTHENTICATION, "Codex authentication is required; re-authenticate")
        if category == USAGE_LIMIT:
            return _Outcome(BLOCKED, "failed", USAGE_LIMIT, "usage limit reached")
        if category == NETWORK:
            return _Outcome(QUEUED, "failed", NETWORK, "network failure")  # state decided in _conclude
        return _Outcome(FAILED, "failed", BACKEND_ERROR, f"backend error: {type(exc).__name__}")
    # ---- observe and heartbeat ---------------------------------------------------------
    async def _observe(self, claimed: ClaimedAttempt, handle: ExecutionHandle) -> _Outcome | None:
        consumer = asyncio.ensure_future(self._consume(claimed, handle))
        beat = asyncio.ensure_future(self._heartbeat(claimed, handle, consumer))
        try:
            last_error = await consumer
        except asyncio.CancelledError:
            if self._fault and not self._stopping:
                return None  # lease or event write failed; the Attempt is left for recovery (7.9)
            raise
        except StoreError as exc:
            with contextlib.suppress(Exception):
                await self._adapter.request_cancel(handle)
            await self._note(f"event persistence failed: {type(exc).__name__}")
            return _Outcome(FAILED, "failed", PERSISTENCE, "recording task events failed")
        finally:
            beat.cancel()
            await asyncio.gather(beat, return_exceptions=True)
        if self._stopping:
            return None  # left for recovery
        result = await self._adapter.get_result(handle)
        return self._outcome_from(result, last_error)
    async def _consume(self, claimed: ClaimedAttempt, handle: ExecutionHandle) -> Mapping[str, Any] | None:
        task_id = int(claimed.task["id"])
        last_error: Mapping[str, Any] | None = None
        async for event in self._adapter.observe(handle):
            if event.kind == "error":
                last_error = event.payload
            await self._record_event(task_id, claimed.attempt_id, event)
        return last_error
    async def heartbeat_once(self, claimed: ClaimedAttempt, handle: ExecutionHandle) -> bool:
        """Extend the lease only while the adapter reports the execution alive (7.2). Returns whether
        the lease was extended. A failed write raises (the caller treats it as a fault, 7.9)."""
        if not await self._adapter.is_alive(handle):
            return False
        now = epoch_ms(self._clock)
        await self._store.run_async(lambda conn: extend_lease(conn, claimed.attempt_id, now, self._lease_ms))
        return True
    async def _heartbeat(self, claimed: ClaimedAttempt, handle: ExecutionHandle, consumer: asyncio.Future[Any]) -> None:
        while True:
            await self._sleep(self._heartbeat_s)
            try:
                await self.heartbeat_once(claimed, handle)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - any lease failure is a fault
                self._fault = True
                await self._note(f"lease write failed: {type(exc).__name__}")
                await self._try_set_fault_gate()
                with contextlib.suppress(Exception):
                    await self._adapter.request_cancel(handle)
                consumer.cancel()
                return
    async def _enter_fault(self, exc: BaseException) -> None:
        self._fault = True
        await self._note(f"persistence failure, no further claims: {type(exc).__name__}")
        await self._try_set_fault_gate()
    async def _try_set_fault_gate(self) -> None:
        now = epoch_ms(self._clock)
        with contextlib.suppress(Exception):
            await self._store.run_async(lambda conn: set_gate(conn, GATE_FAULT, True, str(now)))
    @staticmethod
    async def _note(message: str) -> None:
        print(f"pixie-runtime: worker: {message}", file=sys.stderr)  # operator-visible, no values
    # ---- events ------------------------------------------------------------------------
    async def _record_event(self, task_id: int, attempt_id: int, event: ApplicationEvent) -> None:
        payload, leak = self._safe_payload(event.payload)
        if leak is not None:
            await self._record_leak(leak, task_id, attempt_id)
        if event.kind not in _NOT_PERSISTED:
            now = epoch_ms(self._clock)
            await self._store.run_async(
                lambda conn: insert_event(conn, now, task_id, attempt_id, event.kind, payload)
            )
        if self._publish is not None:
            with contextlib.suppress(Exception):
                await self._publish(EVENT_NAME, {"task_id": task_id, "kind": event.kind, "payload": payload})
    def _safe_payload(self, payload: Mapping[str, Any]) -> tuple[dict[str, Any], LeakBlocked | None]:
        """Redact the JSON form; if a credential shape survives, drop the payload and report the leak."""
        text = json.dumps(dict(payload), sort_keys=True, default=str)
        try:
            return json.loads(self._redactor.guard(text, "event")), None
        except LeakBlocked as exc:
            return {"redacted": "credential_leak_blocked"}, exc
    async def _record_leak(self, exc: LeakBlocked, task_id: int, attempt_id: int) -> None:
        with contextlib.suppress(Exception):
            await asyncio.to_thread(
                record_credential_leak_blocked,
                self._store, self._clock, exc.sink, tuple(exc.keys), task_id=task_id, attempt_id=attempt_id,
            )  # fmt: skip
    # ---- outcome mapping ---------------------------------------------------------------
    def _outcome_from(self, result: ExecutionResult, last_error: Mapping[str, Any] | None) -> _Outcome:
        if result.status == "completed":
            return _Outcome(SUCCEEDED, "succeeded", text=result.final_text or "")
        if result.status == "interrupted":
            return _Outcome(FAILED, "interrupted", INTERRUPTED, "execution interrupted")
        category = result.error_category
        if category == "refs_persistence":
            return _Outcome(FAILED, "failed", PERSISTENCE, "persisting the backend reference mapping failed")
        if category == AUTHENTICATION:
            return _Outcome(BLOCKED, "failed", AUTHENTICATION, "Codex authentication is required; re-authenticate")
        if category == USAGE_LIMIT:
            limit = (last_error or {}).get("limit")
            reset = (last_error or {}).get("reset_at")
            msg = "usage limit reached"
            if limit:
                msg += f": {self._redactor.redact(str(limit))}"
            if reset:
                msg += f"; resets {self._redactor.redact(str(reset))}"
            return _Outcome(BLOCKED, "failed", USAGE_LIMIT, msg)
        if category == NETWORK:
            return _Outcome(QUEUED, "failed", NETWORK, "network failure")  # state decided in _conclude
        return _Outcome(FAILED, "failed", BACKEND_ERROR, "the backend reported an error")
    # ---- conclusion --------------------------------------------------------------------
    async def _conclude(self, claimed: ClaimedAttempt, outcome: _Outcome) -> None:
        task_id, attempt_id = int(claimed.task["id"]), claimed.attempt_id
        try:
            if outcome.category == NETWORK and outcome.state == QUEUED:
                outcome = await self._decide_network(task_id, attempt_id, outcome)
            if outcome.category == AUTHENTICATION:
                await self._store.run_async(lambda conn: set_gate(conn, GATE_AUTH_REQUIRED, True))
            if outcome.state in (SUCCEEDED, FAILED):
                await self._finalize_with_result(claimed, outcome)
            else:
                await self._finish_tx(claimed, outcome)
        except StoreError as exc:
            await self._enter_fault(exc)
    async def _decide_network(self, task_id: int, attempt_id: int, outcome: _Outcome) -> _Outcome:
        """Property 33: re-queue iff retry-safe and retries remain; review when an action is
        recorded; otherwise `failed` with `network` after max retries (Operator ruling on 5.9)."""
        def _read(conn: sqlite3.Connection) -> tuple[str, int, int]:
            t = conn.execute("SELECT retries_used, max_retries FROM tasks WHERE id = ?", (task_id,)).fetchone()
            return retry_safety(conn, task_id, attempt_id), int(t["retries_used"]), int(t["max_retries"])
        safety, used, maximum = await self._store.run_async(_read)
        if safety == REVIEW_REQUIRED:
            return _Outcome(BLOCKED, "failed", POSSIBLE_EXTERNAL_ACTION,
                            "a network failure occurred after a possible external action; review before retrying")  # fmt: skip
        if used < maximum:
            delay = min(self._backoff_max, self._backoff_min * (2**used))
            self._not_before[task_id] = self._clock.monotonic() + delay
            return _Outcome(QUEUED, "failed", NETWORK, "network failure; retrying")
        return _Outcome(FAILED, "failed", NETWORK, "network failure persisted after the maximum retries; check the connection and resume")  # fmt: skip
    async def _finish_tx(self, claimed: ClaimedAttempt, o: _Outcome) -> None:
        """Attempt end and a non-terminal (blocked, queued) transition in one transaction."""
        task_id, attempt_id = int(claimed.task["id"]), claimed.attempt_id
        now = epoch_ms(self._clock)
        def _tx(conn: sqlite3.Connection) -> None:
            end_attempt(conn, task_id, attempt_id, now, outcome=o.attempt_outcome, error_category=o.category)
            if o.state == QUEUED:
                conn.execute("UPDATE tasks SET retries_used = retries_used + 1 WHERE id = ?", (task_id,))
            apply_transition(conn, task_id, o.state, now, attempt_id=attempt_id,
                             error_category=o.category, error_message=o.message)  # fmt: skip
            if o.category == POSSIBLE_EXTERNAL_ACTION:
                create_retry_review(conn, task_id, attempt_id, now)
        await self._store.run_async(_tx)
    async def _finalize_with_result(self, claimed: ClaimedAttempt, o: _Outcome) -> None:
        """14.1/14.2: Result first, then the terminal transition in its own transaction."""
        task = claimed.task
        task_id, attempt_id = int(task["id"]), claimed.attempt_id
        persistence_error: str | None = None
        try:
            now = epoch_ms(self._clock)
            if o.state == SUCCEEDED:
                text = self._redactor.guard(o.text or "", "result")
                path = await asyncio.to_thread(write_result_file, task["results_dir"], text)
                summary, result_path = text[:SUMMARY_LIMIT], str(path)
            else:
                summary, result_path = (o.message or "")[:SUMMARY_LIMIT], None
            await self._store.run_async(
                lambda conn: insert_result(
                    conn, task_id, o.state, now, summary=summary, result_path=result_path
                )
            )
        except LeakBlocked as exc:
            await self._record_leak(exc, task_id, attempt_id)
            persistence_error = "result blocked: a credential was found in the output"
        except (OSError, StoreError, sqlite3.Error) as exc:
            persistence_error = self._redactor.redact(f"{type(exc).__name__}: {exc}")
        if persistence_error is not None:
            err = persistence_error
            now = epoch_ms(self._clock)
            with contextlib.suppress(StoreError):
                await self._store.run_async(
                    lambda conn: conn.execute("UPDATE tasks SET persistence_error = ? WHERE id = ?", (err, task_id))
                )
            await self._note("result persistence failed; Task finishes without delivery")
        now = epoch_ms(self._clock)
        def _tx(conn: sqlite3.Connection) -> None:
            end_attempt(conn, task_id, attempt_id, now, outcome=o.attempt_outcome, error_category=o.category)
            apply_transition(conn, task_id, o.state, now, attempt_id=attempt_id,
                             error_category=o.category, error_message=o.message)  # fmt: skip
            if o.state == SUCCEEDED:
                insert_event(conn, now, task_id, attempt_id, "result_persisted" if persistence_error is None else "warning",
                             {"persistence_error": persistence_error is not None})  # fmt: skip
        await self._store.run_async(_tx)
        if persistence_error is None:
            await self._tell("result_persisted", {"task_id": task_id, "state": o.state})
    async def _tell(self, kind: str, data: dict[str, Any]) -> None:
        if self._notify is not None:
            with contextlib.suppress(Exception):
                await self._notify(kind, data)
# ---- Runtime hooks ---------------------------------------------------------------------
def attach_worker(
    runtime: Any,
    adapter: CodexAdapter,
    *,
    redactor: Redactor | None = None,
    sleep: Sleeper = asyncio.sleep,
    **kwargs: Any,
) -> dict[str, Worker]:
    """Register the Worker with the Runtime hooks. At serve time: start the adapter, build the Worker with
    `claims_allowed` bound to the Runtime (false after SIGTERM), start the loop. At shutdown: stop claims,
    then close the adapter. The returned dict holds the Worker under `"worker"` once started."""
    holder: dict[str, Worker] = {}
    async def _start(rt: Any) -> None:
        await adapter.start()
        server = getattr(rt, "rpc_server", None)
        publish = kwargs.pop("publish", None) or (server.publish if server is not None else None)
        worker = Worker(
            store=rt.store, clock=rt.clock, adapter=adapter, config=rt.config, paths=rt.paths,
            instance_id=rt.instance_id, redactor=redactor, claims_allowed=lambda: rt.claims_allowed,
            sleep=sleep, publish=publish, **kwargs,
        )  # fmt: skip
        holder["worker"] = worker
        worker.start()
    async def _stop(rt: Any) -> None:
        worker = holder.get("worker")
        if worker is not None:
            await worker.stop()
        await adapter.close()
    runtime.add_async_startup_step(_start)
    runtime.add_async_shutdown_step(_stop)
    return holder
