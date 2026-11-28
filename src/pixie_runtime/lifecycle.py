# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""The Task lifecycle: the single State transition table (requirement 5.13).

Pure module: no I/O. Every other module asks `check_transition`; no transition is
defined anywhere else. The Store trigger on `tasks` only backs up the terminal rule.
"""

from __future__ import annotations

from types import MappingProxyType

QUEUED = "queued"
RUNNING = "running"
AWAITING_APPROVAL = "awaiting_approval"
BLOCKED = "blocked"
SUCCEEDED = "succeeded"
FAILED = "failed"
CANCELLED = "cancelled"

STATES: frozenset[str] = frozenset({QUEUED, RUNNING, AWAITING_APPROVAL, BLOCKED, SUCCEEDED, FAILED, CANCELLED})
TERMINAL_STATES: frozenset[str] = frozenset({SUCCEEDED, FAILED, CANCELLED})

# Requirement 5.13, exactly. Terminal States map to the empty set.
TRANSITIONS = MappingProxyType(
    {
        QUEUED: frozenset({RUNNING, CANCELLED}),
        RUNNING: frozenset({AWAITING_APPROVAL, SUCCEEDED, FAILED, BLOCKED, QUEUED, CANCELLED}),
        AWAITING_APPROVAL: frozenset({RUNNING, QUEUED, FAILED, SUCCEEDED, BLOCKED, CANCELLED}),
        BLOCKED: frozenset({QUEUED, FAILED, CANCELLED}),
        SUCCEEDED: frozenset(),
        FAILED: frozenset(),
        CANCELLED: frozenset(),
    }
)


class LifecycleError(Exception):
    """Base for rejected transitions. `code` is the RPC error code."""

    code = "INVALID_STATE"

    def __init__(self, current: str, requested: str, message: str) -> None:
        super().__init__(message)
        self.current = current
        self.requested = requested

    def details(self) -> dict[str, str]:
        return {"current": self.current, "requested": self.requested}


class InvalidState(LifecycleError):
    """The transition is not in the table (4.6)."""

    code = "INVALID_STATE"


class TerminalState(LifecycleError):
    """The Task is already terminal (5.2)."""

    code = "TERMINAL"


def is_terminal(state: str) -> bool:
    return state in TERMINAL_STATES


def is_allowed(current: str, requested: str) -> bool:
    """True when the table permits `current` -> `requested`. Unknown States are not allowed."""
    return requested in TRANSITIONS.get(current, frozenset())


def check_transition(current: str, requested: str) -> None:
    """Raise `TerminalState` or `InvalidState` unless `current` -> `requested` is permitted.

    A terminal current State is always `TerminalState`, even for a same-State request.
    """
    if requested not in STATES:
        raise InvalidState(current, requested, f"unknown State {requested!r}")
    if current in TERMINAL_STATES:
        raise TerminalState(current, requested, f"Task is terminal ({current}); cannot move to {requested}")
    if not is_allowed(current, requested):
        raise InvalidState(
            current, requested, f"transition from {current} to {requested} is not permitted"
        )
