# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Wire protocol of the Runtime socket (design: RPC server and client interface).

Newline-delimited JSON. Requests `{id, method, params}`, responses `{id, result}` or
`{id, error: {code, message, data}}`, server push `{event, data}`. The first request on a
connection is `hello{client_type, protocol}`.
"""

from __future__ import annotations

import json
from typing import Any

PROTOCOL_VERSION = 1
MAX_LINE_BYTES = 1024 * 1024
COMMIT_DEADLINE_S = 10.0  # mutating methods (Requirement 12.3)
PEER_CHECK_BUDGET_S = 1.0  # foreign connections are closed well within this (10.2)
CONNECT_TIMEOUT_S = 5.0  # Runtime-unavailable detection (10.5, 11.2)

CLIENT_TYPES = frozenset({"chat", "cli", "doctor"})
UNSUPPORTED_NAMESPACES = frozenset({"voice", "audio", "transcription", "speech"})

HELLO = "hello"

# Error codes from the design. Data fields are noted next to the code.
NOT_FOUND = "NOT_FOUND"
TERMINAL = "TERMINAL"
INVALID_STATE = "INVALID_STATE"  # data: current, requested
ALREADY_RESOLVED = "ALREADY_RESOLVED"
INVALID_ARGUMENT = "INVALID_ARGUMENT"  # data: field
UNSUPPORTED_OPERATION = "UNSUPPORTED_OPERATION"
STORE_ERROR = "STORE_ERROR"
NOT_REGISTERED = "NOT_REGISTERED"
TIMEOUT = "TIMEOUT"
PROPOSAL_LIMIT = "PROPOSAL_LIMIT"
PROPOSAL_EXPIRED = "PROPOSAL_EXPIRED"
PROPOSAL_CONSUMED = "PROPOSAL_CONSUMED"
PROPOSAL_DISCARDED = "PROPOSAL_DISCARDED"
AMBIGUOUS_PROPOSAL = "AMBIGUOUS_PROPOSAL"
PREVIEW_CHANGED = "PREVIEW_CHANGED"  # data: preview
# Not in the design list: an unexpected handler failure (message carries only the type name).
INTERNAL_ERROR = "INTERNAL_ERROR"
# Client-side only: never sent by the server (10.5, 11.2).
RUNTIME_UNAVAILABLE = "RUNTIME_UNAVAILABLE"

SERVER_ERROR_CODES = frozenset(
    {
        NOT_FOUND,
        TERMINAL,
        INVALID_STATE,
        ALREADY_RESOLVED,
        INVALID_ARGUMENT,
        UNSUPPORTED_OPERATION,
        STORE_ERROR,
        NOT_REGISTERED,
        TIMEOUT,
        PROPOSAL_LIMIT,
        PROPOSAL_EXPIRED,
        PROPOSAL_CONSUMED,
        PROPOSAL_DISCARDED,
        AMBIGUOUS_PROPOSAL,
        PREVIEW_CHANGED,
        INTERNAL_ERROR,
    }
)


class ProtocolError(Exception):
    """An error that is returned to the caller as `{code, message, data}`."""

    def __init__(self, code: str, message: str = "", **data: Any) -> None:
        self.code = code
        self.message = message or code
        self.data = data
        super().__init__(f"{code}: {self.message}")

    def to_wire(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "data": self.data}


def is_unsupported_namespace(method: str) -> bool:
    """Prefix check for the voice, audio, transcription and speech namespaces (20.7)."""
    head = method.split(".", 1)[0].strip().lower()
    return head in UNSUPPORTED_NAMESPACES


def encode(message: dict[str, Any]) -> bytes:
    return json.dumps(message, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8") + b"\n"


def decode(line: bytes) -> dict[str, Any]:
    """Parse one framed line into a JSON object. Raises ProtocolError(INVALID_ARGUMENT)."""
    try:
        value = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ProtocolError(INVALID_ARGUMENT, "message is not valid JSON", field="message") from None
    if not isinstance(value, dict):
        raise ProtocolError(INVALID_ARGUMENT, "message must be a JSON object", field="message")
    return value


def request(req_id: int | str, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"id": req_id, "method": method, "params": params or {}}


def ok(req_id: Any, result: Any) -> dict[str, Any]:
    return {"id": req_id, "result": result}


def fail(req_id: Any, error: ProtocolError) -> dict[str, Any]:
    return {"id": req_id, "error": error.to_wire()}


def event(name: str, data: Any) -> dict[str, Any]:
    return {"event": name, "data": data}
