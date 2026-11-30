# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Chat_Client rendering logic without a tty (task 6.8). Validates: Requirements 11.3, 11.4, 11.10, 11.11."""
from __future__ import annotations

from typing import Any

from pixie_runtime.chat import ChatSession


class RecordingUI:
    def __init__(self) -> None:
        self.out: list[str] = []

    def line(self, text: str) -> None:
        self.out.append(text + "\n")

    def stream(self, text: str) -> None:
        self.out.append(text)

    async def read_line(self, prompt: str) -> str | None:
        return None

    async def confirm(self, question: str) -> bool:
        return False


def _session() -> tuple[ChatSession, RecordingUI]:
    ui = RecordingUI()
    s = ChatSession(None, ui)  # type: ignore[arg-type]  # events need no client
    s.conversation_id = 1
    return s, ui


def _ev(s: ChatSession, name: str, **data: Any) -> None:
    s.handle_event(name, {"conversation_id": 1, **data})


def test_task_update_does_not_alter_or_interrupt_streaming_reply() -> None:
    s, ui = _session()
    _ev(s, "message_delta", turn_id=1, delta="Hel")
    s.handle_event("task.event", {"task_id": 4, "kind": "running", "payload": {}})
    _ev(s, "message_delta", turn_id=1, delta="lo")
    _ev(s, "turn_finished", turn_id=1, state="complete", error=None)
    assert "".join(ui.out) == "Hel\n[task update] T-4 running\nlo\n"


def test_failed_turn_keeps_partial_text_and_reports_incomplete() -> None:
    s, ui = _session()
    _ev(s, "message_delta", turn_id=2, delta="part")
    _ev(s, "turn_finished", turn_id=2, state="failed", error="network")
    assert "".join(ui.out) == "part\nerror: the reply was incomplete (network)\n"


def test_queue_indicator_shows_position_once_and_not_after_start() -> None:
    s, ui = _session()
    _ev(s, "turn_queued", turn_id=3, position=2)
    _ev(s, "turn_queued", turn_id=3, position=2)
    _ev(s, "turn_started", turn_id=3)
    assert ui.out == ["[waiting (position 2)]\n", "[turn started]\n"]


def test_other_conversation_and_message_deltas_in_task_events_are_ignored() -> None:
    s, ui = _session()
    s.handle_event("message_delta", {"conversation_id": 9, "turn_id": 1, "delta": "x"})
    s.handle_event("task.event", {"task_id": 1, "kind": "message_delta", "payload": {}})
    assert ui.out == []
