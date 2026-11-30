# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Chat_Client: `pixie chat` (task 6.8; Requirements 11.1 to 11.4, 11.7, 11.9 to 11.12).

Logic and rendering are separate. `ChatSession` holds all behaviour and talks to the Runtime
only through `RuntimeClient` (never the Store, never Codex types). It writes through the small
`ChatUI` protocol, so tests drive it with a scripted UI and no tty. `PromptToolkitUI` is the
real renderer (V-2 selected prompt_toolkit: `PromptSession.prompt_async` inside `patch_stdout`,
so pushed output lands above the input line and a half-typed message stays on the prompt).

Concurrency: one task reads Operator input, another consumes pushed events. A turn is only
submitted (`conversations.send_turn` answers at once), so the input loop is free while a reply
streams or a Task runs; `/status` and other commands are answered on their own round trip (11.9).
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
from collections.abc import Sequence
from typing import Any, Protocol

from pixie_runtime.client import RpcError, RuntimeClient, RuntimeUnavailable
from pixie_runtime.paths import RuntimePaths

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_UNAVAILABLE = 69

PROMPT = "you> "
HELP = (
    "commands: /new [title]  /resume [C-n]  /task [--project DIR] [--profile P] <request>  /tasks [state]\n"
    "          /status  /results  /result <task id>  /stop  /quit   (anything else is sent as a message)"
)
# Events that carry Task progress. `task.event` is published by the Worker; message text is not an update.
_TASK_EVENT = "task.event"
_TASK_UPDATE = "task_update"
_NOT_UPDATES = frozenset({"message_delta", "message"})


class ChatUI(Protocol):
    """What the session needs from a renderer."""

    def line(self, text: str) -> None:
        """Print one complete entry (it must appear above the input line)."""

    def stream(self, text: str) -> None:
        """Print a streamed segment without ending the line."""

    async def read_line(self, prompt: str) -> str | None:
        """Read one line of Operator input; None on end of input."""

    async def confirm(self, question: str) -> bool:
        """Ask a yes/no question; the default is no."""


def _one_line(text: Any, width: int = 80) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= width else s[: width - 1] + "…"


class ChatSession:
    def __init__(self, client: RuntimeClient, ui: ChatUI) -> None:
        self._client = client
        self._ui = ui
        self.conversation_id: int | None = None
        self.display_id = ""
        self._line_open = False  # a streamed reply line has no newline yet
        self._shown: set[int] = set()  # turn ids with streamed text on screen
        self._started: set[int] = set()
        self._positions: dict[int, int] = {}
        self._quit = False

    # -- rendering helpers ---------------------------------------------------------

    def _entry(self, text: str) -> None:
        """A complete entry. A streaming reply is only ended with a newline, never altered (11.11)."""
        if self._line_open:
            self._ui.stream("\n")
            self._line_open = False
        self._ui.line(text)

    def _error(self, exc: RpcError) -> None:
        detail = f" ({', '.join(f'{k}={v}' for k, v in exc.data.items())})" if exc.data else ""
        self._entry(f"error: {exc.code}: {exc.message}{detail}")

    def _show_messages(self, messages: Sequence[dict[str, Any]]) -> None:
        for m in messages:
            role, text = m.get("role"), m.get("content", "")
            if role == "user":
                self._entry(f"you> {text}")
            elif role == "assistant":
                suffix = "  [incomplete]" if m.get("status") == "partial" else ""
                self._entry(f"pixie> {text}{suffix}")
            elif role == "task_update":
                self._entry(f"[task update] {text}")
            else:
                self._entry(f"[{role}] {text}")

    # -- start ---------------------------------------------------------------------

    async def start(self) -> None:
        """Subscribe, report unread Results, then open or resume a Conversation (11.1, 11.7, 11.12).
        The Conversation identifier is shown before the first message is accepted."""
        await self._client.call("events.subscribe", {"events": []})
        await self._show_unread()
        latest = (await self._client.call("conversations.latest_resumable")).get("conversation")
        if latest is not None:
            title = f" {latest['title']!r}" if latest.get("title") else ""
            if await self._ui.confirm(f"Resume {latest['display_id']}{title}? [y/N] "):
                await self._select(await self._client.call("conversations.resume", {"conversation_id": latest["id"]}))
                return
        conv = (await self._client.call("conversations.create"))["conversation"]
        self._set_conversation(conv)

    def _set_conversation(self, conv: dict[str, Any]) -> None:
        self.conversation_id = conv["id"]
        self.display_id = conv.get("display_id") or f"C-{conv['id']}"
        self._shown.clear()
        self._started.clear()
        self._positions.clear()
        self._entry(f"Conversation {self.display_id}")

    async def _select(self, resumed: dict[str, Any]) -> None:
        self._set_conversation(resumed["conversation"])
        self._show_messages(resumed.get("messages") or [])

    async def _show_unread(self) -> None:
        unread = await self._client.call("results.list", {"unread_only": True})
        if unread:
            self._entry(f"{len(unread)} unread Result(s). Type /results to list them, /result <task id> to read one.")

    # -- events --------------------------------------------------------------------

    def handle_event(self, name: str, data: Any) -> None:
        data = data if isinstance(data, dict) else {}
        if name in (_TASK_EVENT, _TASK_UPDATE):
            self._task_update(name, data)
            return
        if data.get("conversation_id") != self.conversation_id:
            return
        turn = data.get("turn_id")
        if name == "turn_queued":
            self._queued(turn, data.get("position"))
        elif name == "turn_started":
            self._started.add(turn)
            if turn in self._positions:
                self._entry("[turn started]")
        elif name == "message_delta":
            self._started.add(turn)
            self._shown.add(turn)
            self._ui.stream(str(data.get("delta", "")))
            self._line_open = True
        elif name == "message":
            msg = data.get("message") or {}
            if msg.get("role") == "assistant" and msg.get("turn_id") not in self._shown:
                self._entry(f"pixie> {msg.get('content', '')}")
        elif name == "turn_finished":
            self._finished(data)
        elif name == "context_warning":
            self._entry(f"[note] earlier context could not be resumed ({data.get('reason', 'unknown')})")

    def _queued(self, turn: Any, position: Any) -> None:
        if turn in self._started or (turn in self._positions and self._positions[turn] == position):
            return
        self._positions[turn] = position  # type: ignore[assignment]  # None when the position is unknown
        where = f" (position {position})" if isinstance(position, int) and position > 0 else ""
        self._entry(f"[waiting{where}]")

    def _finished(self, data: dict[str, Any]) -> None:
        turn = data.get("turn_id")
        self._started.discard(turn)
        self._positions.pop(turn, None)
        if self._line_open:
            self._ui.stream("\n")
            self._line_open = False
        if data.get("state") != "complete":
            # The partial reply stays on screen; the Operator can send the next message (11.4).
            why = data.get("error") or data.get("state")
            self._ui.line(f"error: the reply was incomplete ({why})")

    def _task_update(self, name: str, data: dict[str, Any]) -> None:
        kind = data.get("kind") or data.get("state")
        if name == _TASK_EVENT and kind in _NOT_UPDATES:
            return
        tid = data.get("task_id")
        label = f"T-{tid}" if isinstance(tid, int) else "task"
        payload = data.get("payload")
        extra = ""
        if isinstance(payload, dict):
            for key in ("state", "to", "message", "reason"):
                if isinstance(payload.get(key), str):
                    extra = f": {_one_line(payload[key])}"
                    break
        self._entry(f"[task update] {label} {kind}{extra}")

    async def pump_events(self) -> None:
        """Consume pushed events until the connection closes."""
        while True:
            ev = await self._client.next_event()
            if ev is None:
                return
            self.handle_event(ev["event"], ev.get("data"))

    # -- input ---------------------------------------------------------------------

    async def input_loop(self) -> None:
        self._ui.line(HELP)
        while not self._quit:
            line = await self._ui.read_line(PROMPT)
            if line is None:
                return
            line = line.strip()
            if not line:
                continue
            try:
                await self.handle_line(line)
            except RuntimeUnavailable:
                raise
            except RpcError as exc:
                self._error(exc)

    async def handle_line(self, line: str) -> None:
        assert self.conversation_id is not None
        if not line.startswith("/"):
            sent = await self._client.call(
                "conversations.send_turn", {"conversation_id": self.conversation_id, "text": line}
            )
            if sent.get("queued"):  # immediate waiting indicator with position (11.10)
                self._queued(sent["turn_id"], sent.get("position"))
            return
        name, _, rest = line[1:].partition(" ")
        name = name.lower()
        if name == "help":
            self._entry(HELP)
        elif name == "result":
            await self._show_result(rest.strip())
        elif name == "stop":
            out = await self._client.call("conversations.cancel_turn", {"conversation_id": self.conversation_id})
            self._entry("[reply cancelled]" if out.get("cancelled") else "[no reply to cancel]")
        else:
            await self._command(name, line)

    async def _command(self, name: str, line: str) -> None:
        out = await self._client.call(
            "conversations.command", {"conversation_id": self.conversation_id, "line": line}
        )
        if name == "quit":
            self._quit = True
            self._entry("bye")
        elif name == "new":
            self._set_conversation(out["conversation"])
        elif name == "resume":
            await self._select(out)
        elif name == "task":
            self._entry(out["confirmation"])  # built from the committed Task identifier (12.2)
        elif name == "tasks":
            rows = out.get("tasks") or []
            if not rows:
                self._entry("no tasks")
            for t in rows:
                self._entry(f"T-{t['id']}  {t['state']:<18} {_one_line(t.get('request'), 60)}")
        elif name == "status":
            self._show_status(out)
        elif name == "results":
            rows = out.get("results") or []
            self._entry(f"{out.get('unread', 0)} unread Result(s)")
            for r in rows:
                flag = "read  " if r.get("read") else "unread"
                self._entry(f"task T-{r['task_id']}  {r['status']:<10} {flag}  {_one_line(r.get('summary'), 60)}")
        else:  # commands added by later tasks: show what the Runtime returned
            self._entry(_one_line({k: v for k, v in out.items() if k != "command"}, 300))

    def _show_status(self, st: dict[str, Any]) -> None:
        counts = ", ".join(f"{k}={v}" for k, v in sorted((st.get("tasks") or {}).items())) or "none"
        self._entry(f"tasks: {counts}")
        for t in st.get("active") or []:
            self._entry(f"  active T-{t['id']} {t['state']}: {_one_line(t.get('request'), 60)}")
        turns = st.get("turns") or {}
        self._entry(f"chat turns: {turns.get('running', 0)} running, {turns.get('queued', 0)} queued")
        self._entry(f"unread Results: {st.get('unread_results', 0)}")
        if st.get("stalled_awaiting_approval"):
            self._entry("a Task is waiting for an Approval")

    async def _show_result(self, arg: str) -> None:
        text = arg.upper().removeprefix("T-")
        if not text.isdigit():
            self._entry("usage: /result <task id>")
            return
        result = await self._client.call("results.get", {"task_id": int(text)})
        self._entry(f"Result for T-{result['task_id']}: {result['status']}")
        if result.get("summary"):
            self._entry(str(result["summary"]))
        for a in result.get("artifacts") or []:
            self._entry(f"  artifact: {a}")
        # Marked read only after it was displayed (11.12).
        if not result.get("read"):
            await self._client.call("results.mark_read", {"result_id": result["id"]})

    # -- run -----------------------------------------------------------------------

    async def run(self) -> int:
        """Start, then run input and event tasks until quit, end of input or connection loss."""
        await self.start()
        pump = asyncio.create_task(self.pump_events())
        inp = asyncio.create_task(self.input_loop())
        try:
            await asyncio.wait({pump, inp}, return_when=asyncio.FIRST_COMPLETED)
            if inp.done():
                inp.result()
                return EXIT_OK
            self._entry("connection to the Runtime was lost")
            return EXIT_UNAVAILABLE
        finally:
            for t in (pump, inp):
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t


class PromptToolkitUI:
    """Renderer for a real terminal (V-2: prompt_toolkit 3.0.53)."""

    def __init__(self) -> None:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.patch_stdout import patch_stdout

        self._session = PromptSession()
        self._patch = patch_stdout()

    def __enter__(self) -> PromptToolkitUI:
        self._patch.__enter__()
        return self

    def __exit__(self, *exc: object) -> None:
        self._patch.__exit__(*exc)

    def line(self, text: str) -> None:
        print(text, flush=True)

    def stream(self, text: str) -> None:
        print(text, end="", flush=True)

    async def read_line(self, prompt: str) -> str | None:
        try:
            return await self._session.prompt_async(prompt)
        except (EOFError, KeyboardInterrupt):
            return None

    async def confirm(self, question: str) -> bool:
        answer = await self.read_line(question)
        return (answer or "").strip().lower() in ("y", "yes")


async def run_chat(paths: RuntimePaths | None, ui: ChatUI) -> int:
    """Connect (5 s limit), then chat. An unreachable Runtime creates no Conversation (11.2)."""
    client = RuntimeClient("chat", paths)
    try:
        await client.connect()
    except RuntimeUnavailable as exc:
        print(f"pixie: Runtime unreachable: {exc.message}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    try:
        return await ChatSession(client, ui).run()
    except RuntimeUnavailable as exc:
        print(f"pixie: Runtime unavailable: {exc.message}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    except RpcError as exc:
        print(f"pixie: error: {exc.code}: {exc.message}", file=sys.stderr)
        return EXIT_ERROR
    finally:
        await client.close()


def main(paths: RuntimePaths | None = None) -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("pixie: chat needs an interactive terminal", file=sys.stderr)
        return EXIT_ERROR

    async def go() -> int:
        with PromptToolkitUI() as ui:
            return await run_chat(paths, ui)

    return asyncio.run(go())
