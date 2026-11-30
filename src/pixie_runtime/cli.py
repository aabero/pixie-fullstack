# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Task_CLI: `pixie status`, `tasks list|show|submit`, `results latest|list|show`, `approvals list`.

Requirements 13.1 to 13.6, 13.8, 13.10, 10.3, 10.5. Every command goes through `client.py`;
this module never opens the Store. Exit codes: 0 success or empty list, 1 operation error
(not found, malformed arguments, store error), 69 Runtime unavailable.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, NoReturn

from pixie_runtime import __version__
from pixie_runtime.client import RpcError, RuntimeClient, RuntimeUnavailable
from pixie_runtime.paths import RuntimePaths

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_UNAVAILABLE = 69

NO_RECORDS = "no records"


class _Parser(argparse.ArgumentParser):
    """Argument errors exit 1 (malformed argument, 13.6), not argparse's 2."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        print(f"pixie: error: {message}", file=sys.stderr)
        raise SystemExit(EXIT_ERROR)


def _task_id(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"task id must be a whole number, got {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"task id must be positive, got {value}")
    return value


def _positive(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a whole number, got {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"expected a positive number, got {value}")
    return value


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="pixie", description="Pixie Task_CLI")
    p.add_argument("--version", action="store_true", help="print the version and exit")
    sub = p.add_subparsers(dest="command", parser_class=_Parser)

    sub.add_parser("status", help="show Runtime status")
    sub.add_parser("chat", help="chat with Pixie in the terminal")

    tasks = sub.add_parser("tasks", help="inspect and submit Tasks")
    tsub = tasks.add_subparsers(dest="action", required=True, parser_class=_Parser)
    tl = tsub.add_parser("list", help="list Tasks, newest first")
    tl.add_argument("--state", action="append", help="only Tasks in this State (repeatable)")
    tl.add_argument("--limit", type=_positive, default=None)
    ts = tsub.add_parser("show", help="show one Task")
    ts.add_argument("task_id", type=_task_id)
    tn = tsub.add_parser("submit", help="submit a Task")
    tn.add_argument("request", help="the request text")
    tn.add_argument("--project-dir", default=None, help="Project_Directory (default: projects.default)")
    tn.add_argument("--profile", default=None, help="Permission_Profile: read-only or workspace-write")
    tn.add_argument("--timeout", type=_positive, default=None, dest="timeout_s", help="seconds")
    tn.add_argument("--max-retries", type=int, default=None)

    results = sub.add_parser("results", help="inspect Results")
    rsub = results.add_subparsers(dest="action", required=True, parser_class=_Parser)
    rsub.add_parser("latest", help="show the newest Result")
    rl = rsub.add_parser("list", help="list Results, newest first")
    rl.add_argument("--unread", action="store_true")
    rl.add_argument("--limit", type=_positive, default=None)
    rs = rsub.add_parser("show", help="show the Result of a Task")
    rs.add_argument("task_id", type=_task_id)

    approvals = sub.add_parser("approvals", help="inspect Approvals")
    asub = approvals.add_subparsers(dest="action", required=True, parser_class=_Parser)
    asub.add_parser("list", help="list pending Approvals")
    return p


# -- formatting ---------------------------------------------------------------------


def _ts(ms: Any) -> str:
    if not isinstance(ms, int):
        return "-"
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M:%SZ")


def _one_line(text: Any, width: int = 60) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= width else s[: width - 1] + "…"


def _fmt_task_row(t: dict[str, Any]) -> str:
    return f"{t['id']:>6}  {t['state']:<18} {t['kind']:<10} {_ts(t['created_at'])}  {_one_line(t['request'])}"


def _print_task(t: dict[str, Any]) -> None:
    print(f"Task {t['id']}")
    for key in ("state", "kind", "profile", "project_dir", "results_dir", "timeout_s", "max_retries"):
        print(f"  {key}: {t.get(key)}")
    print(f"  created: {_ts(t['created_at'])}")
    print(f"  updated: {_ts(t['updated_at'])}")
    print(f"  request: {t['request']}")
    if t.get("pending_approvals"):
        print(f"  pending approvals: {t['pending_approvals']}")
    attempts = t.get("attempts") or []
    if attempts:
        print("  attempts:")
        for a in attempts:
            print(f"    #{a['seq']} {a['state']} outcome={a['outcome'] or '-'} error={a['error_category'] or '-'}")
    res = t.get("result")
    if res:
        print(f"  result: {res['status']} (id {res['id']}) {_one_line(res.get('summary'), 100)}")
    events = t.get("events") or []
    if events:
        print("  events:")
        for e in events:
            print(f"    {_ts(e['ts'])} {e['type']}")


def _print_result(r: dict[str, Any]) -> None:
    print(f"Result {r['id']} (task {r['task_id']})")
    print(f"  status: {r['status']}")
    print(f"  created: {_ts(r['created_at'])}")
    print(f"  read: {'yes' if r.get('read') else 'no'}")
    if r.get("summary"):
        print(f"  summary: {r['summary']}")
    if r.get("result_path"):
        print(f"  file: {r['result_path']}")
    for a in r.get("artifacts") or []:
        print(f"  artifact: {a}")
    for d in r.get("deliveries") or []:
        print(f"  delivery: {d['channel']} {d['status']}")


# -- commands -----------------------------------------------------------------------


async def _run(args: argparse.Namespace, client: RuntimeClient) -> int:
    cmd = args.command
    if cmd == "status":
        st = await client.call("runtime.status")
        pending = await client.call("approvals.list", {"status": "pending"})
        print(f"instance: {st['instance_id']}")
        print(f"version: {st['version']}")
        print(f"ready: {'yes' if st['ready'] else 'no'}")
        print(f"shutting down: {'yes' if st['shutting_down'] else 'no'}")
        print(f"schema version: {st['schema_version']}")
        print(f"pending approvals: {len(pending)}")
        return EXIT_OK
    if cmd == "tasks":
        if args.action == "list":
            params: dict[str, Any] = {}
            if args.state:
                params["states"] = args.state
            if args.limit:
                params["limit"] = args.limit
            rows = await client.call("tasks.list", params)
            if not rows:
                print(NO_RECORDS)
            for t in rows:
                print(_fmt_task_row(t))
            return EXIT_OK
        if args.action == "show":
            _print_task(await client.call("tasks.get", {"task_id": args.task_id}))
            return EXIT_OK
        if args.action == "submit":
            params = {"request": args.request}
            for src, dst in (
                ("project_dir", "project_dir"),
                ("profile", "profile"),
                ("timeout_s", "timeout_s"),
                ("max_retries", "max_retries"),
            ):
                value = getattr(args, src)
                if value is not None:
                    params[dst] = value
            task = await client.call("tasks.submit", params)
            # The identifier is shown only after the commit response arrived (13.4).
            print(f"submitted task {task['id']}")
            return EXIT_OK
    if cmd == "results":
        if args.action == "latest":
            rows = await client.call("results.list", {"limit": 1})
            if not rows:
                print(NO_RECORDS)
            else:
                _print_result(rows[0])
            return EXIT_OK
        if args.action == "list":
            params = {"unread_only": args.unread}
            if args.limit:
                params["limit"] = args.limit
            rows = await client.call("results.list", params)
            if not rows:
                print(NO_RECORDS)
            for r in rows:
                print(f"{r['id']:>6}  task {r['task_id']:<6} {r['status']:<10} {_ts(r['created_at'])}  "
                      f"{'read' if r.get('read') else 'unread'}  {_one_line(r.get('summary'))}")  # fmt: skip
            return EXIT_OK
        if args.action == "show":
            _print_result(await client.call("results.get", {"task_id": args.task_id}))
            return EXIT_OK
    if cmd == "approvals" and args.action == "list":
        rows = await client.call("approvals.list", {"status": "pending"})
        if not rows:
            print(NO_RECORDS)
        for a in rows:
            print(f"{a['id']:>6}  task {a['task_id']:<6} {a['kind']:<22} {_ts(a['created_at'])}")
        return EXIT_OK
    raise AssertionError("unreachable command")  # pragma: no cover


async def _execute(args: argparse.Namespace, paths: RuntimePaths | None) -> int:
    async with RuntimeClient("cli", paths) as client:
        return await _run(args, client)


def main(argv: Sequence[str] | None = None, *, paths: RuntimePaths | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    try:
        args = build_parser().parse_args(args_list)
    except SystemExit as exc:  # --help exits 0; malformed input exits 1
        return exc.code if isinstance(exc.code, int) else EXIT_ERROR
    if args.version:
        print(f"pixie {__version__}")
        return EXIT_OK
    if args.command is None:
        build_parser().print_usage(sys.stderr)
        print("pixie: error: a command is required", file=sys.stderr)
        return EXIT_ERROR
    if args.command == "chat":
        from pixie_runtime import chat

        return chat.main(paths)
    try:
        return asyncio.run(_execute(args, paths))
    except RuntimeUnavailable as exc:
        print(f"pixie: Runtime unavailable: {exc.message}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    except RpcError as exc:
        detail = f" ({', '.join(f'{k}={v}' for k, v in exc.data.items())})" if exc.data else ""
        print(f"pixie: error: {exc.code}: {exc.message}{detail}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
