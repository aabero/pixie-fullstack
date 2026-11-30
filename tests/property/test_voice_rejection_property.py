# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Property 31: Voice operations are rejected without side effects (task 6.14)."""
from __future__ import annotations

import asyncio
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from pixie_runtime import protocol
from pixie_runtime.client import RpcError, RuntimeClient
from pixie_runtime.clock import Clock
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.server import RpcServer
from pixie_runtime.store import Store
from pixie_runtime.tasks import TaskDefaults, TaskService


class FixedClock(Clock):
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return 0.0


_namespaces = st.sampled_from(sorted(protocol.UNSUPPORTED_NAMESPACES))
_cased = _namespaces.flatmap(
    lambda ns: st.sampled_from([ns, ns.upper(), ns.capitalize(), f" {ns}"])
)
_suffix = st.one_of(
    st.just(""),
    st.text(max_size=20).map(lambda s: "." + s),
    st.sampled_from([".start", ".stop", ".transcribe", ".say", ".status", ".list", ".get"]),
)
_methods = st.tuples(_cased, _suffix).map(lambda t: t[0] + t[1])
_json_values = st.recursive(
    st.none() | st.booleans() | st.integers(-(2**31), 2**31) | st.text(max_size=20),
    lambda kids: st.lists(kids, max_size=3) | st.dictionaries(st.text(max_size=8), kids, max_size=3),
    max_leaves=8,
)
_params = st.dictionaries(st.text(max_size=8), _json_values, max_size=4)


def _dump(conn) -> list[str]:
    return list(conn.iterdump())


async def _scenario(root: Path, calls: list[tuple[str, dict]]) -> None:
    paths = RuntimePaths(root / "home")
    clock = FixedClock()
    proj = root / "proj"
    proj.mkdir()
    store = Store.open(paths, clock)
    server = RpcServer(paths, clock)
    try:
        TaskService(store, clock, paths, TaskDefaults()).create(
            request="seed", kind="cli", project_dir=str(proj), profile="read-only"
        )
        vault = root / "vault"
        vault.mkdir()
        (vault / "note.md").write_text("keep")
        before_db = await asyncio.to_thread(store.run, _dump)
        before_methods = set(server._methods)
        await server.start()
        async with RuntimeClient("cli", paths, connect_timeout=2.0) as client:
            for method, params in calls:
                try:
                    await client.call(method, params, timeout=5.0)
                except RpcError as exc:
                    assert exc.code == protocol.UNSUPPORTED_OPERATION, (method, exc.code)
                else:
                    raise AssertionError(f"{method!r} was accepted")
        after_db = await asyncio.to_thread(store.run, _dump)
        assert after_db == before_db
        assert set(server._methods) == before_methods
        assert sorted(p.name for p in vault.iterdir()) == ["note.md"]
        assert (vault / "note.md").read_text() == "keep"
    finally:
        await server.stop()
        store.close()


# Feature: pixie-phase0-runtime, Property 31: Voice operations are rejected without side effects
# **Validates: Requirements 20.7**
@settings(max_examples=100, deadline=None)
@given(calls=st.lists(st.tuples(_methods, _params), min_size=1, max_size=3))
def test_voice_namespace_methods_rejected_without_side_effects(calls) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(_scenario(Path(tmp), calls))


def test_voice_namespaces_cannot_be_registered(tmp_path: Path) -> None:
    server = RpcServer(RuntimePaths(tmp_path / "h"), FixedClock())

    async def handler(_ctx, _params):
        return {}

    for ns in sorted(protocol.UNSUPPORTED_NAMESPACES):
        try:
            server.register(f"{ns}.start", handler)
        except ValueError:
            continue
        raise AssertionError(f"{ns}.start was registered")
