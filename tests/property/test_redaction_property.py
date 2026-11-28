# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Property 22: Redaction and leak blocking (task 5.5)."""

from __future__ import annotations

import base64
import logging
from urllib.parse import quote, quote_plus

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from pixie_runtime.redaction import LeakBlocked, RedactingFilter, Redactor

# Synthetic secrets only. They start with "SYN~" and filler text never uses 'S' or '~', so
# removing a secret cannot splice neighbouring filler into a new occurrence.
_SECRET_BODY = st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 /+=&%@", min_size=8, max_size=24)
secret_values = _SECRET_BODY.map(lambda s: "SYN~" + s)
credentials = st.lists(secret_values, min_size=1, max_size=4, unique=True).map(
    lambda vals: [(f"KEY_{i}", v) for i, v in enumerate(vals)]
)
filler = st.text(alphabet="abcdefghijklmnopqrstuvwxyz \n.,:", max_size=30)


def _forms(value: str) -> set[str]:
    raw = value.encode()
    out = {value, quote(value, safe=""), quote_plus(value)}
    for enc in (base64.b64encode, base64.urlsafe_b64encode):
        b64 = enc(raw).decode()
        out |= {b64, b64.rstrip("=")}
    return out


@st.composite
def scenario(draw):
    creds = draw(credentials)
    pieces = []
    for _ in range(draw(st.integers(1, 6))):
        pieces.append(draw(filler))
        _, value = draw(st.sampled_from(creds))
        pieces.append(draw(st.sampled_from(sorted(_forms(value)))))
    pieces.append(draw(filler))
    return creds, "".join(pieces)


# Feature: pixie-phase0-runtime, Property 22: Redaction and leak blocking
# **Validates: Requirements 15.2, 15.5**
@settings(max_examples=200, deadline=None)
@given(scenario())
def test_redacted_output_has_no_credential_form_and_is_idempotent(case) -> None:
    creds, text = case
    redactor = Redactor(creds)
    out = redactor.redact(text)
    for _, value in creds:
        for form in _forms(value):
            assert form not in out
    assert "[REDACTED:" in out
    assert redactor.redact(out) == out
    assert redactor.guard(text, "test") == out
    assert redactor.find_leaks(out) == []


# Feature: pixie-phase0-runtime, Property 22: Redaction and leak blocking
# **Validates: Requirements 15.2, 15.5**
@settings(max_examples=200, deadline=None)
@given(scenario(), st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_-", min_size=20, max_size=40))
def test_surviving_credential_pattern_discards_output_without_value(case, tail) -> None:
    creds, text = case
    redactor = Redactor(creds)
    unconfigured = "sk-" + tail  # token shape that is not a configured credential
    seen: list[LeakBlocked] = []
    with pytest.raises(LeakBlocked) as info:
        redactor.guard(text + " " + unconfigured, "event", seen.append)
    assert seen == [info.value]
    assert info.value.sink == "event"
    rendered = str(info.value) + repr(info.value.keys)
    assert unconfigured not in rendered and tail not in rendered
    for _, value in creds:
        for form in _forms(value):
            assert form not in rendered


# Feature: pixie-phase0-runtime, Property 22: Redaction and leak blocking
# **Validates: Requirements 15.2, 15.5**
@settings(max_examples=100, deadline=None)
@given(scenario(), st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_-", min_size=20, max_size=40))
def test_log_filter_never_emits_credentials(case, tail) -> None:
    creds, text = case
    leaks: list[LeakBlocked] = []
    flt = RedactingFilter(Redactor(creds), leaks.append)
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "msg %s", (text,), None)
    assert flt.filter(record)
    rendered = record.getMessage()
    for _, value in creds:
        for form in _forms(value):
            assert form not in rendered
    assert leaks == []

    leaky = logging.LogRecord("t", logging.INFO, __file__, 1, "x %s", ("sk-" + tail,), None)
    assert flt.filter(leaky)
    assert tail not in leaky.getMessage()
    assert len(leaks) == 1 and leaks[0].sink == "log"
