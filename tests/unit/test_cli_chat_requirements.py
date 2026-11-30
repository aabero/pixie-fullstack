# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Requirement-level unit tests for Task_CLI and Chat_Client (task 6.16).

Validates: Requirements 11.1, 11.2, 11.9, 11.10, 11.11, 13.1, 13.5, 13.6, 13.8.
Complements tests/unit/test_chat.py and the integration tests from tasks 6.7 and 6.8.
Only the 1,000-Task read uses a wall-clock bound; the 0.1 s connect timeouts are the only
other real waiting (a silent peer cannot be simulated without it).
"""
from __future__ import annotations

import asyncio
import functools
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from pixie_runtime import chat, protocol
from pixie_runtime.chat import ChatSession
from pixie_runtime.cli import main
from pixie_runtime.client import RuntimeClient, RuntimeUnavailable
from pixie_runtime.clock import Clock
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.repo import epoch_ms
from pixie_runtime.runtime import Runtime
from pixie_runtime.rpc_tasks import attach_task_methods
from pixie_runtime.server import attach


class FixedClock(Clock):
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return 0.0


class RecordingUI:
    def __init__(self, answers: list[bool] | None = None) -> None:
        self.out: list[str] = []
        self.answers = answers or []
        self.questions: list[str] = []

    def line(self, text: str) -> None:
        self.out.append(text + "\n")

    def stream(self, text: str) -> None:
        self.out.append(text)

    async def read_line(self, prompt: str) -> str | None:
        return None

    async def confirm(self, question: str) -> bool:
        self.questions.append(question)
        return self.answers.pop(0) if self.answers else False

    @property
    def text(self) -> str:
        return "".join(self.out)


class StubClient:
    """Stands in for RuntimeClient: answers each method from a table and records the calls."""

    def __init__(self, replies: dict[str, Any], events: list[dict[str, Any] | None] | None = None) -> None:
        self.replies = replies
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._events = list(events or [])

    async def call(self, method: str, params: dict[str, Any] | None = None, **_kw: Any) -> Any:
        self.calls.append((method, dict(params or {})))
        reply = self.replies[method]
        return reply(params) if callable(reply) else reply

    async def next_event(self) -> dict[str, Any] | None:
        return self._events.pop(0) if self._events else None

    def methods(self) -> list[str]:
        return [m for m, _ in self.calls]


def _session(client: StubClient, ui: RecordingUI) -> ChatSession:
    return ChatSession(client, ui)  # type: ignore[arg-type]


# -- 11.1, 11.2: connect-time limits and unreachable error -------------------------------


def test_connect_limit_is_five_seconds_by_default() -> None:
    assert protocol.CONNECT_TIMEOUT_S == 5.0
    assert RuntimeClient("chat", RuntimePaths(Path("/nonexistent")))._connect_timeout == 5.0


@pytest.fixture
async def silent_peer(tmp_path: Path):
    """A socket that accepts connections but never answers `hello`."""
    paths = RuntimePaths(tmp_path / "h")
    paths.socket_file.parent.mkdir(parents=True)
    server = await asyncio.start_unix_server(lambda r, w: None, path=str(paths.socket_file))
    try:
        yield paths
    finally:
        server.close()
        await server.wait_closed()


async def test_client_gives_up_on_a_peer_that_never_answers_hello(silent_peer) -> None:
    client = RuntimeClient("chat", silent_peer, connect_timeout=0.1)
    with pytest.raises(RuntimeUnavailable):
        await client.connect()


async def test_chat_reports_unreachable_and_creates_no_conversation_on_connect_timeout(
    silent_peer, monkeypatch, capsys
) -> None:
    monkeypatch.setattr(chat, "RuntimeClient", functools.partial(RuntimeClient, connect_timeout=0.1))
    ui = RecordingUI()
    assert await chat.run_chat(silent_peer, ui) == chat.EXIT_UNAVAILABLE == 69
    assert ui.out == [] and ui.questions == []  # nothing displayed, so no Conversation was opened
    assert "unreachable" in capsys.readouterr().err


async def test_refused_connection_to_a_stale_socket_is_unavailable(tmp_path: Path, capsys) -> None:
    paths = RuntimePaths(tmp_path / "h")
    paths.socket_file.parent.mkdir(parents=True)
    import socket

    s = socket.socket(socket.AF_UNIX)
    s.bind(str(paths.socket_file))  # bound, never listening: connect is refused
    s.close()
    ui = RecordingUI()
    assert await chat.run_chat(paths, ui) == 69
    assert ui.out == []


# -- 11.1: Conversation identifier is shown before any message is accepted --------------


async def test_start_shows_conversation_identifier_and_no_turn_is_sent() -> None:
    client = StubClient(
        {
            "events.subscribe": {},
            "results.list": [],
            "conversations.latest_resumable": {"conversation": None},
            "conversations.create": {"conversation": {"id": 7, "display_id": "C-7"}},
        }
    )
    ui = RecordingUI()
    s = _session(client, ui)
    await s.start()
    assert ui.text == "Conversation C-7\n"
    assert "conversations.send_turn" not in client.methods()
    assert ui.questions == []  # nothing to resume, nothing asked


# -- 11.10: queued indicator with position, removed on start ------------------------------


async def test_queued_turn_shows_position_at_once_and_clears_on_start() -> None:
    client = StubClient({"conversations.send_turn": {"turn_id": 5, "queued": True, "position": 3}})
    ui = RecordingUI()
    s = _session(client, ui)
    s.conversation_id = 1
    await s.handle_line("hello")
    assert ui.text == "[waiting (position 3)]\n"  # shown from the send response, before any event
    s.handle_event("turn_queued", {"conversation_id": 1, "turn_id": 5, "position": 3})
    assert ui.text.count("[waiting") == 1  # the event does not repeat it
    s.handle_event("turn_started", {"conversation_id": 1, "turn_id": 5})
    assert ui.text.endswith("[turn started]\n")
    s.handle_event("turn_queued", {"conversation_id": 1, "turn_id": 5, "position": 2})
    assert ui.text.count("[waiting") == 1  # a late queue event after the start is not shown again


async def test_unqueued_turn_shows_no_indicator() -> None:
    client = StubClient({"conversations.send_turn": {"turn_id": 1, "queued": False}})
    ui = RecordingUI()
    s = _session(client, ui)
    s.conversation_id = 1
    await s.handle_line("hello")
    assert ui.out == []


async def test_queued_without_known_position_still_shows_indicator() -> None:
    client = StubClient({"conversations.send_turn": {"turn_id": 2, "queued": True}})
    ui = RecordingUI()
    s = _session(client, ui)
    s.conversation_id = 1
    await s.handle_line("hello")
    assert ui.text == "[waiting]\n"


# -- 11.9: input stays responsive while a Task runs --------------------------------------


async def test_status_is_answered_on_its_own_round_trip_while_a_reply_streams() -> None:
    status = {"tasks": {"running": 1}, "active": [{"id": 4, "state": "running", "request": "r"}],
              "turns": {"running": 1, "queued": 0}, "unread_results": 0}  # fmt: skip
    client = StubClient({"conversations.command": status})
    ui = RecordingUI()
    s = _session(client, ui)
    s.conversation_id = 1
    s.handle_event("message_delta", {"conversation_id": 1, "turn_id": 1, "delta": "Hel"})
    await s.handle_line("/status")
    assert client.methods() == ["conversations.command"]
    assert "active T-4 running: r" in ui.text and ui.text.startswith("Hel\n")


# -- streaming (11.3 behaviour in 11.x rendering) -----------------------------------------


async def test_each_delta_is_rendered_when_received_and_message_is_not_duplicated() -> None:
    events = [
        {"event": "message_delta", "data": {"conversation_id": 1, "turn_id": 1, "delta": "Hi "}},
        {"event": "message_delta", "data": {"conversation_id": 1, "turn_id": 1, "delta": "there"}},
        {"event": "message", "data": {"conversation_id": 1, "message": {"role": "assistant", "turn_id": 1,
                                                                        "content": "Hi there"}}},
        {"event": "turn_finished", "data": {"conversation_id": 1, "turn_id": 1, "state": "complete"}},
    ]  # fmt: skip
    ui = RecordingUI()
    s = _session(StubClient({}, events), ui)
    s.conversation_id = 1
    await s.pump_events()
    assert ui.out == ["Hi ", "there", "\n"]  # segments in order; the final message is not printed twice


# -- 11.7: resume offer -------------------------------------------------------------------

_LATEST = {"conversation": {"id": 3, "display_id": "C-3", "title": "notes"}}


def _resume_client() -> StubClient:
    return StubClient(
        {
            "events.subscribe": {},
            "results.list": [],
            "conversations.latest_resumable": _LATEST,
            "conversations.resume": {
                "conversation": {"id": 3, "display_id": "C-3"},
                "messages": [{"role": "user", "content": "hello"}, {"role": "assistant", "content": "Hi"}],
            },
            "conversations.create": {"conversation": {"id": 4, "display_id": "C-4"}},
        }
    )


async def test_resume_offer_names_the_conversation_and_declining_creates_a_new_one() -> None:
    client, ui = _resume_client(), RecordingUI(answers=[False])
    s = _session(client, ui)
    await s.start()
    assert "C-3" in ui.questions[0] and "notes" in ui.questions[0]
    assert "conversations.resume" not in client.methods()
    assert s.display_id == "C-4" and "Conversation C-4" in ui.text


async def test_accepting_the_resume_offer_resumes_and_replays_messages() -> None:
    client, ui = _resume_client(), RecordingUI(answers=[True])
    s = _session(client, ui)
    await s.start()
    assert "conversations.create" not in client.methods()
    assert s.conversation_id == 3
    assert ui.text == "Conversation C-3\nyou> hello\npixie> Hi\n"


# -- 11.11: Task update rendering ---------------------------------------------------------


def test_task_update_is_a_distinct_entry_and_keeps_earlier_output() -> None:
    ui = RecordingUI()
    s = _session(StubClient({}), ui)
    s.conversation_id = 1
    s.handle_event("task.event", {"task_id": 9, "kind": "state_changed", "payload": {"to": "running"}})
    s.handle_event("task.event", {"task_id": 9, "kind": "message_delta"})  # chat text is not an update
    assert ui.out == ["[task update] T-9 state_changed: running\n"]


def test_task_update_while_streaming_ends_the_open_line_but_not_its_text() -> None:
    ui = RecordingUI()
    s = _session(StubClient({}), ui)
    s.conversation_id = 1
    s.handle_event("message_delta", {"conversation_id": 1, "turn_id": 1, "delta": "partial"})
    s.handle_event("task_update", {"task_id": 2, "state": "succeeded"})
    s.handle_event("message_delta", {"conversation_id": 1, "turn_id": 1, "delta": " more"})
    assert ui.out == ["partial", "\n", "[task update] T-2 succeeded\n", " more"]


# -- Task_CLI against a real Runtime ------------------------------------------------------


@pytest.fixture
async def served(tmp_path: Path) -> AsyncIterator[tuple[Runtime, RuntimePaths]]:
    paths = RuntimePaths(tmp_path / "h")
    runtime = Runtime(paths, FixedClock(), notifier=lambda: None)
    attach(runtime)
    attach_task_methods(runtime)
    runtime.start()
    serving = asyncio.create_task(runtime.serve())
    await asyncio.sleep(0)
    try:
        yield runtime, paths
    finally:
        runtime.request_shutdown()
        await asyncio.wait_for(serving, 5)
        runtime.shutdown()


async def cli(paths: RuntimePaths, *argv: str) -> int:
    return await asyncio.to_thread(main, list(argv), paths=paths)


def _count(runtime: Runtime, table: str = "tasks") -> int:
    return runtime.store.run(lambda c: c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def _seed(runtime: Runtime, n: int, project: Path) -> None:
    now = epoch_ms(runtime.clock)

    def tx(conn: Any) -> None:
        conn.executemany(
            "INSERT INTO tasks(kind, request, project_dir, profile, results_dir, state, repeatable,"
            " max_retries, timeout_s, created_at, updated_at) VALUES ('cli',?,?,?,'','queued',0,3,300,?,?)",
            [(f"request {i}", str(project), "read-only", now, now) for i in range(n)],
        )

    runtime.store.run(tx)


async def test_reading_from_a_store_with_1000_tasks_finishes_within_two_seconds(served, tmp_path, capsys) -> None:
    runtime, paths = served
    _seed(runtime, 1000, tmp_path)
    assert _count(runtime) == 1000
    for argv in (("tasks", "list"), ("tasks", "show", "500"), ("status",), ("results", "latest"),
                 ("approvals", "list")):  # fmt: skip
        started = time.monotonic()
        code = await cli(paths, *argv)
        elapsed = time.monotonic() - started
        out = capsys.readouterr().out
        assert code == 0 and out.strip(), argv
        assert elapsed < 2.0, (argv, elapsed)
    await cli(paths, "tasks", "list")
    assert len(capsys.readouterr().out.strip().splitlines()) == 1000  # all Tasks, newest first


async def test_submit_prints_identifier_only_after_commit_and_exits_zero(served, tmp_path, capsys) -> None:
    runtime, paths = served
    assert await cli(paths, "tasks", "submit", "do it", "--project-dir", str(tmp_path), "--profile", "read-only") == 0
    assert capsys.readouterr().out.strip() == "submitted task 1"
    assert _count(runtime) == 1  # the printed identifier names a committed row


@pytest.mark.parametrize(
    "argv",
    [
        ("tasks", "submit"),  # missing request
        ("tasks", "submit", "x", "--timeout", "0"),  # malformed number
        ("tasks", "submit", "x", "--profile", "root"),  # profile rejected by the Runtime
        ("tasks", "submit", "  ", "--profile", "read-only"),  # blank request
        ("tasks", "list", "--state", "nonsense"),
        ("tasks", "list", "--limit", "abc"),
        ("results", "show"),
        ("bogus",),
    ],
)
async def test_failed_or_malformed_commands_exit_one_and_leave_the_store_unchanged(
    served, tmp_path, capsys, argv
) -> None:
    runtime, paths = served
    full = argv + ("--project-dir", str(tmp_path)) if argv[:2] == ("tasks", "submit") else argv
    assert await cli(paths, *full) == 1
    assert capsys.readouterr().err.strip() != ""
    assert _count(runtime) == 0


async def test_list_with_no_matching_records_prints_no_records_and_exits_zero(served, tmp_path, capsys) -> None:
    runtime, paths = served
    _seed(runtime, 2, tmp_path)
    assert await cli(paths, "tasks", "list", "--state", "failed") == 0
    assert capsys.readouterr().out.strip() == "no records"
    assert await cli(paths, "results", "list", "--unread") == 0
    assert capsys.readouterr().out.strip() == "no records"


async def test_unknown_task_id_is_reported_as_not_found_with_exit_one(served, tmp_path, capsys) -> None:
    runtime, paths = served
    _seed(runtime, 1, tmp_path)
    before = runtime.store.run(lambda c: c.execute("SELECT updated_at, state FROM tasks").fetchall())
    for argv in (("tasks", "show", "99"), ("results", "show", "99")):
        assert await cli(paths, *argv) == 1
        assert "NOT_FOUND" in capsys.readouterr().err
    assert await cli(paths, "tasks", "show", "0") == 1  # ids start at 1
    after = runtime.store.run(lambda c: c.execute("SELECT updated_at, state FROM tasks").fetchall())
    assert [tuple(r) for r in before] == [tuple(r) for r in after]
    assert _count(runtime, "events") == 0


def test_runtime_unavailable_cli_exits_69_quickly(tmp_path, capsys) -> None:
    paths = RuntimePaths(tmp_path / "none")
    started = time.monotonic()
    assert main(["status"], paths=paths) == 69
    assert time.monotonic() - started < 5.0
    assert "unavailable" in capsys.readouterr().err

