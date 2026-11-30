# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Adapter protocol, capability record and Application_Event types (requirements 2.1 to 2.6).

Callers see only the application types defined here. No Codex or Claude type appears.
"""
from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field, fields
from typing import Any, Literal, Protocol, runtime_checkable

# ---- Application_Event kinds (design, "Event mapping") -------------------------------
THREAD_STARTED = "thread_started"
TURN_STARTED = "turn_started"
MESSAGE_DELTA = "message_delta"
MESSAGE = "message"
COMMAND = "command"
FILE_CHANGE = "file_change"
TOOL_CALL = "tool_call"
PROGRESS = "progress"
APPROVAL_REQUESTED = "approval_requested"
CANCEL_ACKNOWLEDGED = "cancel_acknowledged"
USAGE = "usage"
RESULT = "result"
ERROR = "error"
UNMAPPED = "unmapped"
PARSE_FAILURE = "parse_failure"

EVENT_KINDS: frozenset[str] = frozenset(
    {
        THREAD_STARTED, TURN_STARTED, MESSAGE_DELTA, MESSAGE, COMMAND, FILE_CHANGE, TOOL_CALL,
        PROGRESS, APPROVAL_REQUESTED, CANCEL_ACKNOWLEDGED, USAGE, RESULT, ERROR, UNMAPPED,
        PARSE_FAILURE,
    }
)

RAW_PAYLOAD_LIMIT = 10_000  # requirement 2.4
DELIVERY_DEADLINE_SECONDS = 1.0  # requirement 2.2


@dataclass(frozen=True, slots=True)
class ApplicationEvent:
    kind: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    # Position in the attempt's emission order, assigned by the delivery queue (0-based).
    seq: int = 0
    # Clock.monotonic() reading at receipt from the backend; None until queued.
    received_at: float | None = None

    def __post_init__(self) -> None:
        if self.kind not in EVENT_KINDS:
            raise ValueError(f"unknown Application_Event kind: {self.kind!r}")


# ---- Capability record ---------------------------------------------------------------
InstructionInjection = Literal["explicit", "codex_home", "inline", "none"]
_INJECTION_VALUES = frozenset({"explicit", "codex_home", "inline"})


@dataclass(frozen=True, slots=True)
class AdapterCapabilities:
    """Every flag defaults to false (or "none"), so an unknown capability fails closed."""

    streaming_events: bool = False
    thread_resume: bool = False
    interrupt: bool = False
    approval_requests: bool = False
    sandbox_read_only: bool = False
    sandbox_writable_roots: bool = False
    read_confinement: bool = False
    host_tools: bool = False
    output_schema: bool = False
    instruction_injection: InstructionInjection = "none"
    model_selection: bool = False
    effort_selection: bool = False
    list_models: bool = False
    auth_probe: bool = False
    unattended_login: bool = False
    backend_pid_report: bool = False

    @classmethod
    def from_mapping(cls, values: Mapping[str, Any]) -> AdapterCapabilities:
        """Build a record from loosely typed values. Missing, unknown-named or non-`True`
        values yield false; an unrecognised `instruction_injection` yields "none"."""
        kwargs: dict[str, Any] = {}
        for f in fields(cls):
            if f.name not in values:
                continue
            raw = values[f.name]
            if f.name == "instruction_injection":
                kwargs[f.name] = raw if raw in _INJECTION_VALUES else "none"
            else:
                kwargs[f.name] = raw is True
        return cls(**kwargs)


# Backend A (Python SDK 0.169.0 / app-server), docs/spike-p0-01-report.md section 15 and the
# task 3.1 addendum. Flags "not verified" in the report are left false. Conditions stay
# with the Doctor probe (`pixie doctor --probe`), which must re-verify each flag.
SPIKE_CAPABILITIES = AdapterCapabilities.from_mapping(
    {
        "streaming_events": True,
        "thread_resume": True,
        "interrupt": True,
        "approval_requests": True,
        "sandbox_read_only": True,
        "sandbox_writable_roots": True,
        "read_confinement": True,
        "host_tools": True,
        "output_schema": False,  # not verified
        "instruction_injection": "explicit",
        "model_selection": True,
        "effort_selection": True,
        "list_models": True,
        "auth_probe": True,
        "unattended_login": True,
        "backend_pid_report": False,  # not verified (17b-11, task 8.1)
    }
)


# ---- Request and reference types ------------------------------------------------------
@dataclass(frozen=True, slots=True)
class SandboxSpec:
    """Bounds for one execution. Confinement is a named permission profile; the Codex
    binary directory is listed in `read_roots` by the planner."""

    mode: str
    cwd: str
    writable_roots: tuple[str, ...] = ()
    read_roots: tuple[str, ...] = ()
    network: bool = False
    approval_policy: str = "never"


@dataclass(frozen=True, slots=True)
class ExecutionRequest:
    """One execution's inputs.

    `thread_config` holds thread-level backend settings the Worker requires (today
    `project_doc_max_bytes = 0`, decision 17b-1: no project `AGENTS.md` is read). A real adapter
    MUST apply every entry to the backend thread (task 8.1) and MUST fail the execution, without
    running it, if it cannot apply one. Fail closed; never ignore an entry. The default is empty.
    """

    instructions: str
    prompt: str
    cwd: str
    sandbox: SandboxSpec
    model: str | None = None
    reasoning_effort: str | None = None
    resume_thread_ref: str | None = None
    host_tools: tuple[str, ...] | None = None
    output_schema: Mapping[str, Any] | None = None
    thread_config: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class BackendRefs:
    """Mapping persisted at Attempt start and updated per turn (requirement 2.5).

    `pid` and `pid_start` are optional: the interface works with `backend_pid_report` false.
    """

    thread_ref: str | None = None
    turn_ref: str | None = None
    pid: int | None = None
    pid_start: str | None = None


@dataclass(frozen=True, slots=True)
class BackendRef:
    """Opaque reference to a backend process or thread, for liveness checks."""

    thread_ref: str | None = None
    pid: int | None = None
    pid_start: str | None = None


@dataclass(frozen=True, slots=True)
class ExecutionHandle:
    attempt_id: str
    refs: BackendRefs = field(default_factory=BackendRefs)


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    status: Literal["completed", "failed", "interrupted"]
    final_text: str | None = None
    error_category: str | None = None
    usage: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ModelCatalog:
    models: tuple[str, ...] = ()
    efforts: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


AuthStatus = Literal["ok", "missing", "expired", "unknown"]
Liveness = Literal["inactive", "active", "unknown"]
Decision = Literal["accept", "decline"]  # never defaulted (requirement 8.19)

OnRefs = Callable[[BackendRefs], Awaitable[None]]


@runtime_checkable
class CodexAdapter(Protocol):
    capabilities: AdapterCapabilities

    async def start(self) -> None: ...
    async def close(self) -> None: ...
    async def check_auth(self) -> AuthStatus: ...
    async def list_models(self) -> ModelCatalog | None: ...
    async def submit(self, req: ExecutionRequest, on_refs: OnRefs) -> ExecutionHandle: ...
    def observe(self, h: ExecutionHandle) -> AsyncIterator[ApplicationEvent]: ...
    async def answer_approval(self, h: ExecutionHandle, approval_ref: str, decision: Decision) -> None: ...
    async def request_cancel(self, h: ExecutionHandle) -> None: ...
    async def get_result(self, h: ExecutionHandle) -> ExecutionResult: ...
    async def is_alive(self, h: ExecutionHandle) -> bool: ...
    async def confirm_inactive(self, ref: BackendRef) -> Liveness: ...
    async def force_stop(self, ref: BackendRef) -> None: ...


# ---- on_refs persistence failure (requirements 2.5, 2.6) -------------------------------
class RefsPersistenceError(Exception):
    """Persisting the Task/Attempt/thread/turn mapping failed. The Attempt is failed."""


class AttemptEnded(Exception):
    """A submission was attempted after the Attempt ended on a persistence failure."""


class RefsReporter:
    """Per-Attempt wrapper around `on_refs`.

    Adapters call `report` after the thread reference and after each turn reference, and
    `ensure_open` before every backend submission. After one `on_refs` failure the Attempt
    is ended: `report` raises `RefsPersistenceError` and `ensure_open` raises `AttemptEnded`.
    """

    def __init__(self, on_refs: OnRefs) -> None:
        self._on_refs = on_refs
        self.failure: BaseException | None = None

    @property
    def ended(self) -> bool:
        return self.failure is not None

    def ensure_open(self) -> None:
        if self.failure is not None:
            raise AttemptEnded("attempt ended: mapping persistence failed")

    async def report(self, refs: BackendRefs) -> None:
        self.ensure_open()
        try:
            await self._on_refs(refs)
        except Exception as exc:
            self.failure = exc
            raise RefsPersistenceError("persisting the backend reference mapping failed") from exc
