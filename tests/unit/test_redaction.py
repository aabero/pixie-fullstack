# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Redactor, leak detector and logging filter (task 5.1; requirements 15.2, 15.5, 15.6)."""

from __future__ import annotations

import base64
import json
import logging
from datetime import UTC, datetime
from urllib.parse import quote, quote_plus

import pytest

from pixie_runtime.clock import Clock
from pixie_runtime.config import Secrets
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.redaction import LeakBlocked, RedactingFilter, Redactor
from pixie_runtime.repo import record_credential_leak_blocked
from pixie_runtime.store import Store

VALUE = "synthetic secret/value+1 =x"
KEY = "example_api_key"


class FakeClock(Clock):
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return 0.0


@pytest.fixture
def redactor() -> Redactor:
    return Redactor([(KEY, VALUE)])


def test_literal_value_is_replaced(redactor):
    assert redactor.redact(f"token={VALUE}!") == f"token=[REDACTED:{KEY}]!"


@pytest.mark.parametrize(
    "encode",
    [
        quote_plus,
        lambda v: quote(v, safe=""),
        lambda v: base64.b64encode(v.encode()).decode(),
        lambda v: base64.urlsafe_b64encode(v.encode()).decode(),
        lambda v: base64.b64encode(v.encode()).decode().rstrip("="),
    ],
)
def test_encodings_are_replaced(redactor, encode):
    encoded = encode(VALUE)
    out = redactor.redact(f"a {encoded} b")
    assert encoded not in out
    assert out == f"a [REDACTED:{KEY}] b"


def test_redaction_is_idempotent(redactor):
    text = f"{VALUE} {quote_plus(VALUE)} {base64.b64encode(VALUE.encode()).decode()} plain"
    once = redactor.redact(text)
    assert redactor.redact(once) == once


def test_no_credentials_leaves_text_unchanged():
    assert Redactor().redact("hello") == "hello"
    assert Redactor([("k", "")]).redact("hello") == "hello"


def test_from_secrets_uses_loader_pairs():
    r = Redactor.from_secrets(Secrets({KEY: VALUE}))
    assert r.redact(VALUE) == f"[REDACTED:{KEY}]"


def test_guard_returns_redacted_text_when_clean(redactor):
    assert redactor.guard(f"x {VALUE}", "event") == f"x [REDACTED:{KEY}]"


def test_leak_hit_discards_output_and_error_has_no_value():
    # A credential whose value equals text inside the placeholder survives redaction.
    r = Redactor([("k", "REDACTED")])
    seen: list[LeakBlocked] = []
    with pytest.raises(LeakBlocked) as exc:
        r.guard("say REDACTED", "summary", seen.append)
    assert seen == [exc.value]
    assert exc.value.sink == "summary"
    assert "REDACTED" not in str(exc.value).replace("[REDACTED", "").replace("credential leak blocked", "")
    assert exc.value.keys == ("k",)


def test_token_shape_is_blocked(redactor):
    with pytest.raises(LeakBlocked) as exc:
        redactor.guard("key sk-" + "a" * 30, "prompt")
    assert exc.value.keys == ("openai_style_key",)


def test_leak_event_is_recorded_without_the_value(tmp_path, monkeypatch):
    monkeypatch.setenv("PIXIE_HOME", str(tmp_path / "home"))
    store = Store.open(RuntimePaths.resolve(), FakeClock())
    try:
        r = Redactor([("k", "REDACTED")])
        with pytest.raises(LeakBlocked) as exc:
            r.guard(
                "say REDACTED",
                "event",
                lambda e: record_credential_leak_blocked(store, FakeClock(), e.sink, e.keys),
            )
        rows = store.run(
            lambda c: c.execute("SELECT type, payload_json FROM events").fetchall()
        )
        assert [row["type"] for row in rows] == ["credential_leak_blocked"]
        assert json.loads(rows[0]["payload_json"]) == {"keys": ["k"], "sink": "event"}
        assert exc.value.sink == "event"
    finally:
        store.close()


def _record(msg, *args, exc_info=None):
    return logging.LogRecord("t", logging.INFO, __file__, 1, msg, args or None, exc_info)


def test_logging_filter_redacts_message_and_args(redactor):
    f = RedactingFilter(redactor)
    rec = _record("value is %s", VALUE)
    assert f.filter(rec)
    assert rec.getMessage() == f"value is [REDACTED:{KEY}]"


def test_logging_filter_redacts_traceback(redactor):
    f = RedactingFilter(redactor)
    try:
        raise RuntimeError(VALUE)
    except RuntimeError:
        import sys

        rec = _record("failed", exc_info=sys.exc_info())
    f.filter(rec)
    assert VALUE not in (rec.exc_text or "")
    assert f"[REDACTED:{KEY}]" in rec.exc_text


def test_logging_filter_discards_leaking_entry():
    seen: list[LeakBlocked] = []
    f = RedactingFilter(Redactor([("k", "REDACTED")]), seen.append)
    rec = _record("say REDACTED")
    assert f.filter(rec)
    assert rec.getMessage() == "[log entry discarded: credential leak blocked]"
    assert seen and seen[0].sink == "log"
