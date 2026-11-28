# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Property 11: Adapter event mapping is total and ordered (task 5.4; requirements 2.2 to 2.4)."""
from __future__ import annotations

import asyncio
import copy
import json
from datetime import UTC, datetime

from hypothesis import given, settings
from hypothesis import strategies as st

from pixie_runtime.adapter import base
from pixie_runtime.adapter.mapper import CODEX_APP_SERVER_TABLE, AttemptEventQueue, map_raw_event
from pixie_runtime.clock import Clock

EXPECTED_KIND = {
    "thread/started": base.THREAD_STARTED,
    "turn/started": base.TURN_STARTED,
    "item/agentMessage/delta": base.MESSAGE_DELTA,
    "thread/tokenUsage/updated": base.USAGE,
    "turn/completed": base.RESULT,
    "error": base.ERROR,
    "item/commandExecution/requestApproval": base.APPROVAL_REQUESTED,
    "item/fileChange/requestApproval": base.APPROVAL_REQUESTED,
    "serverRequest/resolved": base.CANCEL_ACKNOWLEDGED,
}


class TickClock(Clock):
    """Injected clock: each monotonic() reading advances by 0.001 s; no real time."""

    def __init__(self) -> None:
        self.t = 0.0

    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        self.t += 0.001
        return self.t


_json_leaf = st.none() | st.booleans() | st.integers() | st.text(max_size=20)
_params = st.dictionaries(
    st.sampled_from(["thread", "turn", "delta", "itemId", "tokenUsage", "error", "message",
                     "command", "cwd", "reason", "requestId", "other"]),
    st.one_of(_json_leaf, st.lists(_json_leaf, max_size=3)),
    max_size=5,
)

supported = st.builds(
    lambda m, p: {"method": m, "params": p}, st.sampled_from(sorted(EXPECTED_KIND)), _params
)
unsupported = st.builds(
    lambda m, p: {"method": m, "params": p},
    st.text(min_size=1, max_size=40).filter(lambda t: t not in EXPECTED_KIND),
    _params,
)
malformed = st.one_of(
    st.text(max_size=200).filter(lambda s: _not_object_json(s)),
    st.binary(max_size=100).filter(lambda b: _not_object_json(b)),
    st.just(None),
    st.integers(),
    st.lists(st.integers(), max_size=3),
    st.just({"params": {}}),
    st.just({"method": ""}),
    st.integers().map(lambda n: {"method": n}),
    st.just({"method": "turn/started", "params": "text"}),
    st.integers(min_value=10_001, max_value=40_000).map(lambda n: "{" + "x" * n),
    st.integers(min_value=10_001, max_value=40_000).map(lambda n: b"\xff" * n),
)


def _not_object_json(value: str | bytes) -> bool:
    """True when `value` does not parse to a JSON object with a usable method (so is malformed)."""
    try:
        parsed = json.loads(value)
    except Exception:
        return True
    return not (isinstance(parsed, dict) and isinstance(parsed.get("method"), str) and parsed["method"])


raw_events = st.one_of(supported, unsupported, malformed)


def _expected(raw: object) -> str:
    if isinstance(raw, dict) and isinstance(raw.get("method"), str) and raw["method"]:
        params = raw.get("params", {})
        if params is None or isinstance(params, dict):
            return EXPECTED_KIND.get(raw["method"], base.UNMAPPED)
    return base.PARSE_FAILURE


@settings(max_examples=200, deadline=None)
@given(st.lists(raw_events, max_size=30))
def test_mapping_is_total_ordered_and_bounded(events):
    # Feature: pixie-phase0-runtime, Property 11: Adapter event mapping is total and ordered
    # **Validates: Requirements 2.2, 2.3, 2.4**
    before = copy.deepcopy(events)
    mapped = [map_raw_event(raw, CODEX_APP_SERVER_TABLE) for raw in events]

    assert events == before  # mapping reads input only (no state change)
    assert len(mapped) == len(events)  # exactly one event per raw event
    for raw, ev in zip(events, mapped, strict=True):
        assert ev.kind == _expected(raw)
        if ev.kind == base.UNMAPPED:
            assert ev.payload == {"raw_type": raw["method"]}
        if ev.kind == base.PARSE_FAILURE:
            assert len(ev.payload["raw_truncated"]) <= 10_000


@settings(max_examples=100, deadline=None)
@given(st.lists(raw_events, max_size=30))
def test_attempt_queue_delivers_in_receipt_order(events):
    # Feature: pixie-phase0-runtime, Property 11: Adapter event mapping is total and ordered
    # **Validates: Requirements 2.2, 2.3, 2.4**
    async def run() -> list[base.ApplicationEvent]:
        queue = AttemptEventQueue(CODEX_APP_SERVER_TABLE, TickClock())
        for raw in events:
            queue.push(raw)
        queue.close()
        return [ev async for ev in queue.events()]

    delivered = asyncio.run(run())
    assert [ev.kind for ev in delivered] == [_expected(raw) for raw in events]
    assert [ev.seq for ev in delivered] == list(range(len(events)))
    times = [ev.received_at for ev in delivered]
    assert times == sorted(times)
