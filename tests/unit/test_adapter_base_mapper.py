# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Adapter protocol, capabilities and event mapper (task 5.2; requirements 2.1 to 2.6)."""
from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from pixie_runtime.adapter import base
from pixie_runtime.adapter.base import (
    AdapterCapabilities,
    AttemptEnded,
    BackendRefs,
    RefsPersistenceError,
    RefsReporter,
    SandboxSpec,
)
from pixie_runtime.adapter.mapper import (
    CODEX_APP_SERVER_TABLE,
    AttemptEventQueue,
    map_raw_event,
)
from pixie_runtime.clock import Clock


class FakeClock(Clock):
    def __init__(self) -> None:
        self.t = 100.0

    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return self.t


def test_supported_type_maps_to_one_event():
    ev = map_raw_event({"method": "turn/started", "params": {"turn": {"id": "t1"}}}, CODEX_APP_SERVER_TABLE)
    assert ev.kind == base.TURN_STARTED
    assert ev.payload == {"turn": {"id": "t1"}}


def test_unsupported_type_is_unmapped_with_raw_type():
    ev = map_raw_event({"method": "turn/moderationMetadata", "params": {}}, CODEX_APP_SERVER_TABLE)
    assert ev.kind == base.UNMAPPED
    assert ev.payload == {"raw_type": "turn/moderationMetadata"}


@pytest.mark.parametrize("raw", ["{not json", b"\xff\xfe", "[1, 2]", {"params": {}}, {"method": 5}, None,
                                 {"method": "turn/started", "params": "x"}])
def test_malformed_is_parse_failure(raw):
    ev = map_raw_event(raw, CODEX_APP_SERVER_TABLE)
    assert ev.kind == base.PARSE_FAILURE
    assert len(ev.payload["raw_truncated"]) <= base.RAW_PAYLOAD_LIMIT


def test_parse_failure_truncates_to_10000_characters():
    ev = map_raw_event("{" + "x" * 50_000, CODEX_APP_SERVER_TABLE)
    assert ev.kind == base.PARSE_FAILURE
    assert len(ev.payload["raw_truncated"]) == 10_000


def test_handler_failure_becomes_parse_failure():
    def boom(_params):
        raise KeyError("x")

    ev = map_raw_event({"method": "a"}, {"a": boom})
    assert ev.kind == base.PARSE_FAILURE


async def test_attempt_queue_delivers_in_emission_order_within_deadline():
    clock = FakeClock()
    q = AttemptEventQueue(CODEX_APP_SERVER_TABLE, clock)
    raws = [
        {"method": "turn/started", "params": {}},
        "garbage",
        {"method": "weird/type", "params": {}},
        json.dumps({"method": "item/agentMessage/delta", "params": {"delta": "a"}}),
        {"method": "turn/completed", "params": {}},
    ]
    for r in raws:
        q.push(r)
        clock.t += 0.1
    q.close()
    got = [e async for e in q.events()]
    assert [e.seq for e in got] == [0, 1, 2, 3, 4]
    assert [e.kind for e in got] == [
        base.TURN_STARTED, base.PARSE_FAILURE, base.UNMAPPED, base.MESSAGE_DELTA, base.RESULT,
    ]
    assert all(q.delivery_lag(e) <= base.DELIVERY_DEADLINE_SECONDS + 0.5 for e in got)  # 0.5 s of fake time
    with pytest.raises(RuntimeError):
        q.push({"method": "x"})


def test_unknown_capability_flags_default_to_false():
    caps = AdapterCapabilities()
    assert not any(v for k, v in vars_of(caps).items() if k != "instruction_injection")
    assert caps.instruction_injection == "none"
    partial = AdapterCapabilities.from_mapping({"interrupt": True, "output_schema": "partly", "bogus": True,
                                                "instruction_injection": "weird"})
    assert partial.interrupt is True
    assert partial.output_schema is False
    assert partial.streaming_events is False
    assert partial.instruction_injection == "none"


def vars_of(obj):
    return {f: getattr(obj, f) for f in obj.__dataclass_fields__}


def test_spike_capabilities_follow_report():
    caps = base.SPIKE_CAPABILITIES
    assert caps.streaming_events and caps.approval_requests and caps.read_confinement
    assert caps.instruction_injection == "explicit"
    assert caps.output_schema is False and caps.backend_pid_report is False


def test_backend_refs_pid_fields_optional():
    refs = BackendRefs(thread_ref="th", turn_ref="tu")
    assert refs.pid is None and refs.pid_start is None
    assert BackendRefs().thread_ref is None


def test_sandbox_spec_has_read_roots():
    spec = SandboxSpec(mode="workspace-write", cwd="/w", read_roots=("/w", "/opt/codex/bin"))
    assert spec.read_roots == ("/w", "/opt/codex/bin")
    assert SandboxSpec(mode="read-only", cwd="/w").read_roots == ()


async def test_on_refs_failure_ends_attempt_without_further_submissions():
    calls: list[BackendRefs] = []

    async def on_refs(refs: BackendRefs) -> None:
        calls.append(refs)
        if len(calls) == 2:
            raise OSError("disk full")

    rep = RefsReporter(on_refs)
    await rep.report(BackendRefs(thread_ref="th"))
    with pytest.raises(RefsPersistenceError):
        await rep.report(BackendRefs(thread_ref="th", turn_ref="t1"))
    assert rep.ended
    with pytest.raises(AttemptEnded):
        rep.ensure_open()
    with pytest.raises(AttemptEnded):
        await rep.report(BackendRefs(thread_ref="th", turn_ref="t2"))
    assert len(calls) == 2
