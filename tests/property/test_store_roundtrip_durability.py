# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Property 3: Store round trip and crash durability (task 4.8).

A short-lived child process (this module run with ``-m``) commits a generated plan of
operations through the real Store, starts one more transition inside a transaction, and
dies with ``os._exit`` before that transaction commits. The parent then reopens the Store
and compares every row with the values the plan implies.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from pixie_runtime.clock import Clock
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.repo import apply_transition
from pixie_runtime.store import Store

REPO_ROOT = Path(__file__).resolve().parents[2]
TERMINAL = {"succeeded", "failed", "cancelled"}

# Valid walks through the Requirement 5.13 table, each starting at `queued`.
PATHS = [
    [],
    ["running"],
    ["running", "succeeded"],
    ["running", "failed"],
    ["running", "awaiting_approval"],
    ["running", "awaiting_approval", "running", "succeeded"],
    ["running", "blocked", "queued"],
    ["cancelled"],
    ["running", "queued", "running", "cancelled"],
]


class _FakeClock(Clock):
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return 1000.0


# -- the child process --------------------------------------------------------------


def _child(plan: dict) -> None:
    store = Store.open(RuntimePaths.resolve(), _FakeClock())

    def run(sql: str, args: tuple) -> int:
        return store.run(lambda c: c.execute(sql, args).lastrowid)

    for c in plan["convs"]:
        run(
            "INSERT INTO conversations(title, codex_thread_ref, status, created_at, last_active_at)"
            " VALUES (?,?,?,?,?)",
            (c["title"], c["ref"], c["status"], c["ts"], c["ts"] + 1),
        )
    for s in plan["schedules"]:
        run(
            "INSERT INTO schedules(kind, cron_expr, timezone, missed_policy, enabled, next_due_at,"
            " task_template_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (s["kind"], s["cron"], s["tz"], s["missed"], s["enabled"], s["due"], s["template"], s["ts"], s["ts"]),
        )
    for t in plan["tasks"]:
        tid = run(
            "INSERT INTO tasks(kind, request, conversation_id, schedule_id, project_dir, profile,"
            " results_dir, state, repeatable, max_retries, timeout_s, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,'queued',?,?,?,?,?)",
            (
                t["kind"], t["request"], t["conv"], t["sched"], t["project_dir"], t["profile"],
                t["results_dir"], t["repeatable"], t["max_retries"], t["timeout_s"], t["ts"], t["ts"],
            ),
        )
        for i, state in enumerate(t["path"]):
            store.run(lambda c, tid=tid, state=state, i=i, t=t: apply_transition(c, tid, state, t["ts"] + 1 + i))
    for a in plan["attempts"]:
        run(
            "INSERT INTO attempts(task_id, seq, instance_id, state, outcome, error_category, started_at,"
            " ended_at, model, active_ms) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (a["task"], a["seq"], a["instance"], a["state"], a["outcome"], a["cat"], a["ts"], a["ts"] + 5,
             a["model"], a["active_ms"]),
        )
    for e in plan["events"]:
        run(
            "INSERT INTO events(ts, task_id, type, payload_json) VALUES (?,?,?,?)",
            (e["ts"], e["task"], e["type"], e["payload"]),
        )
    for r in plan["results"]:
        run(
            "INSERT INTO results(task_id, status, summary, result_path, artifacts_json, created_at)"
            " VALUES (?,?,?,?,?,?)",
            (r["task"], r["status"], r["summary"], r["path"], r["artifacts"], r["ts"]),
        )
    for d in plan["deliveries"]:
        run(
            "INSERT INTO deliveries(result_id, channel, status, attempted_at, last_error) VALUES (?,?,?,?,?)",
            (d["result"], d["channel"], d["status"], d["ts"], d["err"]),
        )
    for p in plan["approvals"]:
        run(
            "INSERT INTO approvals(task_id, attempt_id, kind, operation_json, operation_hash, status,"
            " created_at) VALUES (?,?,?,?,?,?,?)",
            (p["task"], p["attempt"], p["kind"], p["op"], p["hash"], p["status"], p["ts"]),
        )

    victim = plan["victim"]
    if victim is not None:

        def torn(conn):
            apply_transition(conn, victim, "cancelled", 999_999)
            os._exit(0)  # abrupt loss before COMMIT

        store.run(torn)
    os._exit(0)  # abrupt loss right after the last commit (no close, no checkpoint)


if __name__ == "__main__":
    _child(json.loads(sys.stdin.read()))


# -- plan strategy ------------------------------------------------------------------

_text = st.text(alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"), max_size=20)
_ts = st.integers(min_value=0, max_value=2_000_000_000_000)
_idx = st.integers(min_value=0, max_value=1000)


@st.composite
def plans(draw) -> dict:
    convs = [
        {"title": draw(st.none() | _text), "ref": draw(st.none() | _text),
         "status": draw(st.sampled_from(["active", "archived", "closed"])), "ts": draw(_ts)}
        for _ in range(draw(st.integers(0, 3)))
    ]
    schedules = [
        {"kind": draw(st.sampled_from(["manual", "one_off", "recurring"])), "cron": draw(st.none() | _text),
         "tz": draw(st.sampled_from(["UTC", "Europe/Madrid"])), "missed": draw(st.sampled_from(["skip", "catch_up"])),
         "enabled": draw(st.integers(0, 1)), "due": draw(st.none() | _ts), "template": draw(_text), "ts": draw(_ts)}
        for _ in range(draw(st.integers(0, 3)))
    ]
    tasks = []
    for _ in range(draw(st.integers(0, 6))):
        kind = draw(st.sampled_from(["chat", "cli", "scheduled", "manual"] if convs else ["cli", "scheduled", "manual"]))
        conv = draw(st.integers(1, len(convs))) if convs and (kind == "chat" or draw(st.booleans())) else None
        sched = draw(st.integers(1, len(schedules))) if schedules and draw(st.booleans()) else None
        tasks.append({
            "kind": kind, "request": draw(_text), "conv": conv, "sched": sched,
            "project_dir": draw(_text), "profile": draw(st.sampled_from(["read-only", "workspace-write"])),
            "results_dir": draw(_text), "repeatable": draw(st.integers(0, 1)), "max_retries": draw(st.integers(0, 5)),
            "timeout_s": draw(st.integers(1, 10_000)), "ts": draw(st.integers(0, 1_000_000_000_000)),
            "path": draw(st.sampled_from(PATHS)),
        })
    n = len(tasks)
    attempts, events, results, deliveries, approvals = [], [], [], [], []
    seqs: dict[int, int] = {}
    if n:
        for _ in range(draw(st.integers(0, 5))):
            tid = draw(st.integers(1, n))
            seqs[tid] = seqs.get(tid, 0) + 1
            outcome = draw(st.sampled_from(["succeeded", "failed", "cancelled", "timed_out", "interrupted", "stale"]))
            attempts.append({
                "task": tid, "seq": seqs[tid], "instance": draw(_text),
                "state": draw(st.sampled_from(["finished", "stale", "interrupted"])), "outcome": outcome,
                "cat": draw(st.none() | _text), "ts": draw(_ts), "model": draw(st.none() | _text),
                "active_ms": draw(st.integers(0, 10**9)),
            })
        for _ in range(draw(st.integers(0, 5))):
            events.append({"task": draw(st.integers(1, n)), "ts": draw(_ts), "type": draw(st.sampled_from(["note", "log"])),
                           "payload": json.dumps({"v": draw(_text)})})
        for tid in draw(st.lists(st.integers(1, n), unique=True, max_size=n)):
            results.append({
                "task": tid, "status": draw(st.sampled_from(["succeeded", "failed", "cancelled"])),
                "summary": draw(st.none() | _text), "path": draw(st.none() | _text),
                "artifacts": draw(st.none() | st.just("[]")),
                # Few distinct values so ties on created_at occur.
                "ts": draw(st.sampled_from([5, 10, 10, 20]) | _ts),
            })
    if results:
        for _ in range(draw(st.integers(0, 4))):
            deliveries.append({
                "result": draw(st.integers(1, len(results))), "channel": draw(st.sampled_from(["cli", "chat"])),
                "status": draw(st.sampled_from(["pending", "delivered", "failed", "skipped"])),
                "ts": draw(st.none() | _ts), "err": draw(st.none() | _text),
            })
    if attempts:
        for _ in range(draw(st.integers(0, 4))):
            a = draw(st.integers(1, len(attempts)))
            approvals.append({
                "task": attempts[a - 1]["task"], "attempt": a,
                "kind": draw(st.sampled_from(["backend_operation", "protected_vault_edit", "retry_review"])),
                "op": json.dumps({"o": draw(_text)}), "hash": draw(_text),
                "status": draw(st.sampled_from(["pending", "granted", "denied", "withdrawn"])), "ts": draw(_ts),
            })
    live = [i + 1 for i, t in enumerate(tasks) if not t["path"] or t["path"][-1] not in TERMINAL]
    victim = draw(st.sampled_from(live)) if live and draw(st.booleans()) else None
    return {"convs": convs, "schedules": schedules, "tasks": tasks, "attempts": attempts, "events": events,
            "results": results, "deliveries": deliveries, "approvals": approvals, "victim": victim}


# -- the property -------------------------------------------------------------------


def _rows(conn, sql: str) -> list[dict]:
    return [dict(r) for r in conn.execute(sql)]


def _pick(rows: list[dict], cols: list[str]) -> list[dict]:
    return [{k: r[k] for k in cols} for r in rows]


# Feature: pixie-phase0-runtime, Property 3: Store round trip and crash durability
# **Validates: Requirements 4.1, 4.5, 6.7, 14.6**
@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(plan=plans())
def test_store_round_trip_and_crash_durability(plan, tmp_path_factory):
    home = tmp_path_factory.mktemp("home")
    env = {**os.environ, "PIXIE_HOME": str(home)}
    proc = subprocess.run(
        [sys.executable, "-m", "tests.property.test_store_roundtrip_durability"],
        input=json.dumps(plan), text=True, capture_output=True, cwd=REPO_ROOT, env=env, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr

    store = Store.open(RuntimePaths(home), _FakeClock())
    try:
        db = store.run(lambda c: {
            t: _rows(c, f"SELECT * FROM {t} ORDER BY id")
            for t in ["conversations", "schedules", "tasks", "attempts", "events", "results", "deliveries", "approvals"]
        })
        listed = store.run(lambda c: _rows(c, "SELECT id, created_at FROM results ORDER BY created_at DESC, id DESC"))
    finally:
        store.close()

    assert _pick(db["conversations"], ["id", "title", "codex_thread_ref", "status", "created_at", "last_active_at"]) == [
        {"id": i + 1, "title": c["title"], "codex_thread_ref": c["ref"], "status": c["status"],
         "created_at": c["ts"], "last_active_at": c["ts"] + 1} for i, c in enumerate(plan["convs"])
    ]
    assert _pick(db["schedules"], ["id", "kind", "cron_expr", "timezone", "missed_policy", "enabled", "next_due_at",
                                   "task_template_json", "created_at", "updated_at"]) == [
        {"id": i + 1, "kind": s["kind"], "cron_expr": s["cron"], "timezone": s["tz"], "missed_policy": s["missed"],
         "enabled": s["enabled"], "next_due_at": s["due"], "task_template_json": s["template"],
         "created_at": s["ts"], "updated_at": s["ts"]} for i, s in enumerate(plan["schedules"])
    ]

    # Tasks: committed fields equal, and each Task shows exactly its committed walk (no partial transition).
    expected_tasks = []
    for i, t in enumerate(plan["tasks"]):
        final = t["path"][-1] if t["path"] else "queued"
        last_ts = t["ts"] + len(t["path"])
        expected_tasks.append({
            "id": i + 1, "kind": t["kind"], "request": t["request"], "conversation_id": t["conv"],
            "schedule_id": t["sched"], "project_dir": t["project_dir"], "profile": t["profile"],
            "results_dir": t["results_dir"], "state": final, "repeatable": t["repeatable"],
            "max_retries": t["max_retries"], "timeout_s": t["timeout_s"], "created_at": t["ts"],
            "updated_at": last_ts, "finished_at": last_ts if final in TERMINAL else None,
        })
    assert len(db["tasks"]) == len(expected_tasks)
    for got, want in zip(db["tasks"], expected_tasks, strict=True):
        assert {k: got[k] for k in want} == want

    state_events = [e for e in db["events"] if e["type"] == "state_changed"]
    for i, t in enumerate(plan["tasks"]):
        walk = [json.loads(e["payload_json"]) for e in state_events if e["task_id"] == i + 1]
        states = ["queued", *t["path"]]
        assert [(w["from"], w["to"]) for w in walk] == list(zip(states, states[1:]))
        assert db["tasks"][i]["state"] == states[-1]
    assert [(e["task_id"], e["ts"], e["type"], e["payload_json"]) for e in db["events"] if e["type"] != "state_changed"] \
        == [(e["task"], e["ts"], e["type"], e["payload"]) for e in plan["events"]]

    assert _pick(db["attempts"], ["id", "task_id", "seq", "instance_id", "state", "outcome", "error_category",
                                  "started_at", "ended_at", "model", "active_ms"]) == [
        {"id": i + 1, "task_id": a["task"], "seq": a["seq"], "instance_id": a["instance"], "state": a["state"],
         "outcome": a["outcome"], "error_category": a["cat"], "started_at": a["ts"], "ended_at": a["ts"] + 5,
         "model": a["model"], "active_ms": a["active_ms"]} for i, a in enumerate(plan["attempts"])
    ]
    assert _pick(db["results"], ["id", "task_id", "status", "summary", "result_path", "artifacts_json", "created_at"]) == [
        {"id": i + 1, "task_id": r["task"], "status": r["status"], "summary": r["summary"], "result_path": r["path"],
         "artifacts_json": r["artifacts"], "created_at": r["ts"]} for i, r in enumerate(plan["results"])
    ]
    assert _pick(db["deliveries"], ["id", "result_id", "channel", "status", "attempted_at", "last_error"]) == [
        {"id": i + 1, "result_id": d["result"], "channel": d["channel"], "status": d["status"],
         "attempted_at": d["ts"], "last_error": d["err"]} for i, d in enumerate(plan["deliveries"])
    ]
    assert _pick(db["approvals"], ["id", "task_id", "attempt_id", "kind", "operation_json", "operation_hash",
                                   "status", "created_at"]) == [
        {"id": i + 1, "task_id": p["task"], "attempt_id": p["attempt"], "kind": p["kind"], "operation_json": p["op"],
         "operation_hash": p["hash"], "status": p["status"], "created_at": p["ts"]}
        for i, p in enumerate(plan["approvals"])
    ]

    # Results come back newest first by creation time.
    stamps = [r["created_at"] for r in listed]
    assert stamps == sorted((r["ts"] for r in plan["results"]), reverse=True)
    assert len(listed) == len(plan["results"])
